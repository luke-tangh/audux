"""Media ownership, approval, retrieval and retry boundaries with isolated synthetic files."""

import asyncio
import io
import json
import shutil
import zipfile
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlmodel import SQLModel, Session, create_engine, select

from app import (
    agent_tasks,
    db,
    organization_tasks as worker,
    provider_runtime,
    scanner,
    tasks,
)
from app.models import (
    AITask,
    AgentCitation,
    AgentToolCall,
    AudioItem,
    OrganizationRunTarget,
    SavedView,
    ScanTask,
    Tag,
    Transcript,
    TranscriptSegment,
)
from app.modules.retrieval.indexes import stage_index_refresh
from app.schemas import SavedViewQuery
from app.services import (
    agent_operation_service as operations,
    agent_service as agent,
    archive_service as archives,
    library_service as library,
    organization_run_service as runs,
    playback_service as play,
    relink_service,
    saved_view_service as views,
    statistics_queries as stats,
)
from app.services.errors import ServiceError
from tests.test_confirmed_inputs import tone
from tests.test_workflow_boundaries import WorkflowFixture


@contextmanager
def reads(engine):
    statements = []

    def count(conn, cursor, statement, *args):
        if statement.startswith("SELECT"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", count)


class TestMediaOwnership(WorkflowFixture):
    def test_selection_detail_exposes_the_replaced_member_at_the_new_revision(self):
        tone(self.path.with_name("other.wav"), 8)
        with Session(self.engine) as s:
            scanner.scan_library_root(s, self.root_id)
            ids = list(s.exec(select(AudioItem.id).order_by(AudioItem.id)))
        scope = {"kind": "selection", "audio_ids": ids}
        preview = self.client.post(
            "/agent/scope-preview", json=scope, headers=self.headers
        ).json()
        original = self.client.post(
            "/agent/conversations",
            headers=self.headers,
            json={"scope": scope, "expected_scope_revision": preview["scope_revision"]},
        ).json()
        assert original["scope_members"] == preview["members"]
        url = f"/agent/conversations/{original['id']}"

        tone(self.path, 42)
        with Session(self.engine) as s:
            scanner.scan_library_root(s, self.root_id)
        rejected = self.client.post(
            url + "/runs",
            headers=self.headers,
            json={
                "content": str(1),
                "expected_scope_revision": original["scope_revision"],
            },
        )
        assert rejected.status_code == 409
        current = self.client.get(url, headers=self.headers).json()
        assert current["scope_revision"] != original["scope_revision"]
        assert current["runs"] == []
        for before, after in zip(
            original["scope_members"], current["scope_members"], strict=True
        ):
            assert before["title"] == after["title"]
            assert before["audio_id"] == after["audio_id"]
            assert (before["media_version"] != after["media_version"]) == (
                after["audio_id"] == self.aid
            )

    @pytest.mark.parametrize("fmt,schema", [(4, 10), (4, 11), (5, 10)])
    def test_incompatible_archive_is_rejected_before_staging(
        self, monkeypatch, tmp_path, fmt, schema
    ):
        export = tmp_path / "exports"
        imports = tmp_path / "imports"
        monkeypatch.setattr(archives, "ARCHIVES_DIR", export)
        monkeypatch.setattr(archives, "IMPORTS_DIR", imports)
        with Session(self.engine) as s:
            source = export / archives.create_archive(s)["file_name"]
            with zipfile.ZipFile(source) as current:
                manifest = json.loads(current.read("manifest.json"))
                data = current.read("data.json")
            manifest.update(format_version=fmt, schema_version=schema)
            raw = io.BytesIO()
            with zipfile.ZipFile(raw, "w") as archive:
                archive.writestr("manifest.json", json.dumps(manifest))
                archive.writestr("data.json", data)
            with pytest.raises(ServiceError) as rejected:
                archives.import_dry_run(s, raw.getvalue())
            assert rejected.value.code == "archive.incompatible"
            assert not list(imports.glob("*"))
            assert s.exec(select(AudioItem.id)).all() == [self.aid]

    @pytest.mark.parametrize("copy_first", [True, False])
    def test_cross_root_copy_never_claims_renamed_original(self, copy_first):
        self.revision()
        other = self.add_library_root(self.root_path / "secondary")
        copy = Path(other.path) / "copy.wav"
        shutil.copyfile(self.path, copy)
        original = self.path.rename(self.path.with_name("renamed.wav"))
        order = [other.id, self.root_id] if copy_first else [self.root_id, other.id]
        with Session(self.engine) as s:
            for root in order * 2:
                scanner.scan_library_root(s, root)
                s.expire_all()
                assert Path(s.get(AudioItem, self.aid).file_path) != copy
            assert Path(s.get(AudioItem, self.aid).file_path) == original
            assert s.exec(select(Transcript.audio_id)).one() == self.aid
            assert len(s.exec(select(AudioItem)).all()) == 2

    def test_distinct_file_identity_requires_confirmed_absence_in_other_root(self):
        other = self.add_library_root(self.root_path / "target")
        copy = Path(other.path) / "moved.wav"
        shutil.copyfile(self.path, copy)
        self.path.unlink()
        with Session(self.engine) as s:
            scanner.scan_library_root(s, other.id)
            assert Path(s.get(AudioItem, self.aid).file_path) != copy
            scanner.scan_library_root(s, self.root_id)
            scanner.scan_library_root(s, other.id)
            assert Path(s.get(AudioItem, self.aid).file_path) == copy

    @pytest.mark.parametrize("create_first", [True, False])
    def test_root_removal_and_queue_admission_lock_before_reading(
        self, monkeypatch, create_first
    ):
        check = library.get_active_scan_task
        observed = []

        def locked(session, root_id):
            observed.append(
                session.connection().connection.driver_connection.in_transaction
            )
            return check(session, root_id)

        monkeypatch.setattr(library, "get_active_scan_task", locked)
        with Session(self.engine) as a, Session(self.engine) as b:
            if create_first:
                task = library.create_scan_task(a, self.root_id)
                with pytest.raises(ServiceError) as blocked:
                    library.delete_library_root(b, self.root_id)
                assert blocked.value.status_code == 409
                assert b.get(ScanTask, task.id).status == "pending"
            else:
                b.get(AudioItem, self.aid)
                library.delete_library_root(a, self.root_id)
                with pytest.raises(ServiceError) as blocked:
                    library.create_scan_task(b, self.root_id)
                assert blocked.value.status_code == 404
        assert observed and all(observed)
        assert self.path.exists()

    def test_old_event_finishes_without_crediting_replacement(self):
        with Session(self.engine) as s:
            v = s.get(AudioItem, self.aid).media_version
            event_id = play.start_playback_event(s, self.aid, 0, v).id
            tone(self.path, 33)
            scanner.scan_library_root(s, self.root_id)
            s.expire_all()
            current = s.get(AudioItem, self.aid)
            assert current.media_version != v
            for finish in (False, True):
                result = play.update_playback_event(
                    s,
                    event_id,
                    listened_seconds=0.75,
                    end_position_seconds=0.75,
                    completed=finish,
                    finish=finish,
                    end_reason=None,
                )
                assert result.media_version == v
                assert result.listened_seconds == 0.75
            report = stats.listening_statistics(s, "2000-01-01")
            assert report["event_count"] == current.play_count == 0
            assert current.last_played_at is None
            assert report["top_audio"] == report["recent_events"] == []
            play.start_playback_event(s, self.aid, 0, current.media_version)
            assert stats.listening_statistics(s, "2000-01-01")["event_count"] == 1

    def test_reexport_before_relink_preserves_root_and_relative_locator(
        self, monkeypatch, tmp_path
    ):
        export = tmp_path / "exports"
        monkeypatch.setattr(archives, "ARCHIVES_DIR", export)
        monkeypatch.setattr(archives, "IMPORTS_DIR", tmp_path / "imports")
        other = self.add_library_root(self.root_path / "secondary")
        for folder in [
            self.path.parent / "one",
            self.path.parent / "two",
            Path(other.path) / "one",
        ]:
            folder.mkdir()
            tone(folder / "same.wav", 23)

        from app.modules.library.portable import encode_locator

        special = ["Q: 01.wav", "Q%3A 01.wav", "D:/Q: 01.wav"]
        if not Path.cwd().drive:
            for index, locator in enumerate(special):
                path = self.path.parent / locator
                path.parent.mkdir(exist_ok=True)
                tone(path, 31 + index)
        else:
            special = []

        def dump(s):
            raw = (export / archives.create_archive(s)["file_name"]).read_bytes()
            rows = archives._read_archive(raw)[1]["tables"]["audio_items"]
            return raw, {
                row["id"]: (row["library_root_id"], row["relative_locator"])
                for row in rows
            }

        with Session(self.engine) as s:
            for root in [self.root_id, other.id]:
                scanner.scan_library_root(s, root)
            raw, before = dump(s)
            assert len(set(before.values())) == 4 + len(special)
            for locator in special:
                assert (self.root_id, encode_locator(locator)) in before.values()
        engine = create_engine(f"sqlite:///{tmp_path / 'empty.sqlite'}")
        monkeypatch.setattr(db, "engine", engine)
        SQLModel.metadata.create_all(engine)
        db.create_current_schema_objects()
        try:
            with Session(engine) as s:
                plan = archives.import_dry_run(s, raw)
                assert archives.execute_import(
                    s, plan["archive_id"], plan["fingerprint"]
                )["ok"]
                assert all(
                    row.is_missing and row.library_root_id is None
                    for row in s.exec(select(AudioItem))
                )
                assert dump(s)[1] == before
                target = tmp_path / "local"
                candidate = target / "chosen" / self.path.name
                candidate.parent.mkdir(parents=True)
                shutil.copyfile(self.path, candidate)
                shutil.copyfile(self.path, target / self.path.name)
                local_id = library.create_library_root(s, str(target)).id
                scanner.scan_library_root(s, local_id)
                preview = relink_service.preview_safe_relink(s, self.aid, str(candidate))
                relink_service.commit_safe_relink(s, self.aid, str(candidate), **preview["confirmation"])
                expected = (local_id, candidate.relative_to(target).as_posix())
                assert dump(s)[1][self.aid] == expected
                library.map_archive_root(s, self.root_id, local_id)
                scanner.scan_library_root(s, local_id)
                assert dump(s)[1][self.aid] == expected
        finally:
            engine.dispose()

    @pytest.mark.parametrize(
        "locator", ["../outside.wav", "/outside.wav", "D:/outside.wav", r"D:\outside.wav", "D:outside.wav", "%2E%2E/out.wav", "dir//out.wav"]
    )
    def test_absolute_or_parent_archive_locator_rejected(self, locator):
        with pytest.raises(ValueError):
            archives._normalize_import_row(
                "audio_items", {"id": 1, "relative_locator": locator}, "fixture"
            )


class TestAdmissionAndRetry(WorkflowFixture):
    def plan(self, session, rid):
        return operations.create_plan_from_proposals(
            session,
            rid,
            [
                {
                    "tool_name": "queue_transcription",
                    "arguments": {"audio_ids": [self.aid]},
                }
            ],
        )

    def test_canceling_task_cannot_satisfy_approval(self):
        task_id = self.enqueue()
        self.claim()
        rid = self.agent_run()
        with Session(self.engine) as s:
            plan = self.plan(s, rid)
            assert plan["items"][0]["after"]["action"] == "reuse"
        response = self.client.post(
            f"/ai-tasks/{task_id}/cancel?expected_attempt=0", headers=self.headers
        )
        assert response.status_code == 200
        with Session(self.engine) as s, pytest.raises(ServiceError) as stale:
            operations.approve_and_execute(s, plan["id"], plan["fingerprint"])
        assert stale.value.code == "agent.operation_target_stale"
        with Session(self.engine) as s, pytest.raises(ServiceError) as blocked:
            self.plan(s, self.agent_run())
        assert blocked.value.code == "transcript.task_active"

    def test_mismatched_active_destination_cannot_be_reused(self):
        task_id = self.enqueue()
        rid = self.agent_run()
        with Session(self.engine) as s:
            task = s.get(AITask, task_id)
            payload = json.loads(task.input_payload)
            payload["asr"]["model_name"] = "different"
            task.input_payload = json.dumps(payload)
            s.commit()
            with pytest.raises(ServiceError) as blocked:
                self.plan(s, rid)
            assert blocked.value.code == "transcript.task_active"

    @pytest.mark.parametrize("replace", [True, False])
    def test_reuse_is_bound_to_the_previewed_attempt(self, replace):
        task_id = self.enqueue()
        rid = self.agent_run()
        with Session(self.engine) as s:
            plan = self.plan(s, rid)
            assert plan["items"][0]["before"]["active_task"]["id"] == task_id
            if replace:
                self.client.post(
                    f"/ai-tasks/{task_id}/cancel?expected_attempt=0",
                    headers=self.headers,
                )
                self.enqueue()
                with pytest.raises(ServiceError) as stale:
                    operations.approve_and_execute(s, plan["id"], plan["fingerprint"])
                assert stale.value.code == "agent.operation_target_stale"
            else:
                assert (
                    operations.approve_and_execute(s, plan["id"], plan["fingerprint"])[
                        "status"
                    ]
                    == "done"
                )
                assert s.exec(select(AITask.id)).all() == [task_id]

    @pytest.mark.parametrize("change", ["none", "manual", "media", "attempt"])
    def test_cancel_mid_batch_only_accepts_verified_outputs(self, monkeypatch, change):
        async def complete(file_path, **kwargs):
            return dict(full_text=str(1), segments=[])

        monkeypatch.setattr(provider_runtime, "transcribe_external_audio", complete)
        tone(self.path.with_name("second.wav"), 8)
        with Session(self.engine) as s:
            scanner.scan_library_root(s, self.root_id)
        rid = self.organize(True)
        worker._preflight_batch(rid, 0, 0, 0)
        ids = worker._prepare_transcriptions(rid, True)
        worker._attach_tasks(rid, tuple(ids))
        asyncio.run(tasks._worker_iteration())
        self.cancel(rid)
        with Session(self.engine) as s:
            tr = s.exec(select(Transcript)).one()
            aid, revision = tr.audio_id, tr.id
            assert aid == self.aid
            if change == "manual":
                self.revision()
            if change == "media":
                tone(self.path, 29)
                scanner.scan_library_root(s, self.root_id)
            if change == "attempt":
                task = s.exec(select(AITask).where(AITask.audio_id == aid)).one()
                task.retry_count += 1
                s.commit()
            if change != "none":
                with pytest.raises(ServiceError) as error:
                    runs.preview_retry(s, rid)
                assert error.value.code == "organization.source_changed"
                return
            preview = runs.preview_retry(s, rid)
            assert preview["asr_ids"] == [i for i in ids if i != aid]
            runs.retry_run(s, rid, fingerprint=preview["fingerprint"], overview=True)
            assert (
                s.exec(
                    select(OrganizationRunTarget.source_transcript_id).where(
                        OrganizationRunTarget.audio_id == aid
                    )
                ).one()
                == revision
            )


class TestBatchReads(WorkflowFixture):
    def recordings(self, count):
        for k in range(1, count):
            tone(self.path.with_name("item" + chr(65 + k) + ".wav"), k)
        with Session(self.engine) as s:
            scanner.scan_library_root(s, self.root_id)
            return list(s.exec(select(AudioItem.id)))

    def test_navigation_reuses_references_only_within_one_request(self):
        with Session(self.engine) as s:
            tag = Tag(name="first")
            s.add(tag)
            s.flush()
            query = SavedViewQuery(tag_ids=[tag.id], library_root_id=self.root_id)
            for i in range(100):
                s.add(
                    SavedView(
                        name=str(i),
                        query_json=views.encode_saved_view_query(query),
                        schema_version=1,
                        sort_order=i,
                    )
                )
            s.add(
                SavedView(
                    name="invalid", query_json="!", schema_version=1, sort_order=101
                )
            )
            s.commit()
            with reads(self.engine) as statements:
                rows = views.list_saved_views(s)
            assert len(statements) <= 3
            assert rows[-1]["definition_error"]
            assert rows[0]["tag_names"] == ["first"]
            tag.name = "second"
            s.commit()
            assert views.list_saved_views(s)[0]["tag_names"] == ["second"]
            s.delete(tag)
            s.commit()
            assert views.list_saved_views(s)[0]["invalid_references"] == ["tag"]

    def test_bulk_attachment_bounds_reads_and_can_reuse_tasks(self):
        ids = self.recordings(25)
        rid = self.organize(True)
        worker._preflight_batch(rid, 0, 0, 0)
        worker._prepare_transcriptions(rid, True)
        with reads(self.engine) as statements:
            attached = worker._attach_tasks(rid, tuple(ids))
        assert len(attached) == 25
        assert len(statements) <= 12
        with reads(self.engine) as statements:
            assert worker._attach_tasks(rid, tuple(ids)) == attached
        assert len(statements) <= 12

    def retrieve(self, count):
        ids = self.recordings(count)
        with Session(self.engine) as s:
            for aid in ids:
                tr = Transcript(
                    audio_id=aid,
                    media_version=s.get(AudioItem, aid).media_version,
                    full_text=str(1),
                )
                s.add(tr)
                s.flush()
                s.add(
                    TranscriptSegment(
                        transcript_id=tr.id,
                        segment_index=0,
                        start_seconds=0,
                        end_seconds=0.5,
                        text=str(1),
                    )
                )
            s.commit()
            stage_index_refresh(s, ids)
            s.commit()
        rid = self.agent_run()
        ctx = agent_tasks._load_agent_run_context(rid)
        allowed, cid = ctx["allowed_ids"], ctx["conversation_id"]
        found = agent_tasks._run_scope_search(
            rid, ctx["question"], 20, 12000, allowed, cid, ctx["scope"]
        )
        _, sources = agent_tasks._source_prompt(found["items"], 12000)
        assert len(sources) == count
        return rid, sources, allowed, cid

    @pytest.mark.parametrize("invalidate", [False, True])
    def test_publication_checks_all_references_in_one_batch(self, invalidate):
        rid, sources, allowed, cid = self.retrieve(20)
        if invalidate:
            with Session(self.engine) as s:
                s.get(Transcript, sources[-1]["revision_id"]).is_current = False
                s.commit()
        answer = {"content": " ".join("[" + item["label"] + "]" for item in sources)}
        with reads(self.engine) as statements:
            agent_tasks._publish_response(rid, answer, sources, allowed, cid)
        assert len(statements) <= 8
        with Session(self.engine) as s:
            assert len(s.exec(select(AgentCitation)).all()) == (0 if invalidate else 20)

    def test_removed_recording_never_leaves_raw_tool_results(self):
        rid, sources, allowed, cid = self.retrieve(2)
        agent_tasks._publish_response(
            rid, {"content": "[C1] [C2]"}, sources, allowed, cid
        )
        with Session(self.engine) as s:
            audit = json.loads(s.exec(select(AgentToolCall.output_json)).one())
            assert len(audit["items"]) == 2
            assert all(
                set(row) <= {"audio_id", "revision_id", "segment_id"}
                for row in audit["items"]
            )
        assert (
            self.client.request(
                "DELETE",
                self.url,
                json=self.deletion_params(self.url),
                headers=self.headers,
            ).status_code
            == 200
        )
        agent.recover_interrupted_agent_runs(self.engine)
        response = self.client.get(f"/agent/runs/{rid}", headers=self.headers).json()
        assert response["message"]["citations"] == []
        assert response["tool_calls"][0]["output"] == audit
