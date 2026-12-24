import json

import pytest
from app.models import (
    AITask,
    AudioItem,
    TranscriptChapter,
)
from app.modules.retrieval.indexes import stage_index_refresh
from app.schemas import (
    AgentRunCreate,
    AgentScope,
    TranscriptChapterCreate,
    TranscriptSegmentUpdate,
)
from app.search import search_audio_ids
from app.services import agent_service, audio_service, retrieval_service
from app.services import transcript_service as revisions
from sqlmodel import Session, select
from tests.api_test_support import ApiIntegrationTest
from tests.api_test_support import confirmed_conversation


class TestArchitecture(ApiIntegrationTest):
    def test_substrings_and_cross_field_search_have_evidence(self):
        a = self.add_audio(self.root_path / "one.wav", root_id=None)
        b = self.add_audio(self.root_path / "two.wav", root_id=None)
        with Session(self.engine) as s:
            s.get(AudioItem, a.id).title_user = "数学"
            s.get(AudioItem, b.id).title_user = "高等数学基础"
            s.get(AudioItem, b.id).author_user = "春季"
            stage_index_refresh(s, [a.id, b.id])
            s.commit()
            res = retrieval_service.search_segments(s, "数学", AgentScope())
            assert len(res["items"]) == len(search_audio_ids(s, "数学")) == 2
            mixed = retrieval_service.search_segments(s, "高等数学基础 春季", AgentScope())
            assert mixed["items"][0]["matched_fields"] == ["title", "author"] and mixed["items"][0]["text"]

    def test_text_only_segment_change_keeps_manual_chapters(self):
        a = self.add_audio(self.root_path / "one.wav", root_id=None)
        with Session(self.engine) as s:
            row = revisions.create_transcript_revision(
                s,
                s.get(AudioItem, a.id),
                language=None,
                full_text=str(1),
                model_name=None,
                source_type="manual",
                segments=[dict(segment_index=0, start_seconds=0, end_seconds=1, text=str(1))],
            )
            s.commit()
            revisions.create_chapter(
                s,
                a.id,
                TranscriptChapterCreate(
                    expected_revision_id=row.id,
                    title="1",
                    start_seconds=0,
                    end_seconds=1,
                ),
            )
            before = revisions.get_transcript(s, a.id)
            after = revisions.update_transcript_segments(
                s,
                a.id,
                [TranscriptSegmentUpdate(id=before["segments"][0]["id"], text=str(2))],
                row.updated_at,
            )
            assert (
                len(before["chapters"]) == len(after["chapters"]) == 1
                and len(s.exec(select(TranscriptChapter.id)).all()) == 2
            )

    @pytest.mark.parametrize("size", [24, 25, 26, 50, 51])
    def test_background_scan_persists_missing_rows_at_every_page_boundary(self, size):
        from app import scanner
        from app.models import ScanTask
        from sqlalchemy import event

        root = self.add_library_root(self.root_path / "demo")
        with Session(self.engine) as s:
            task = ScanTask(root_id=root.id)
            s.add(task)
            for i in range(size):
                s.add(
                    AudioItem(
                        file_name=f"{i}.wav",
                        file_path=str(self.root_path / "demo" / f"{i}.wav"),
                        library_root_id=root.id,
                    )
                )
            s.commit()
            tid = task.id
        counts = []

        @event.listens_for(self.engine, "before_cursor_execute")
        def count(conn, cur, stmt, params, ctx, many):
            if "FROM audio_items" in stmt:
                counts.append(1)

        with Session(self.engine) as s:
            report = scanner.scan_library_root(s, root.id, tid)
        with Session(self.engine) as s:
            assert (
                report["missing"] == size
                and len(counts) < 4
                and not s.exec(select(AudioItem.id).where(AudioItem.is_missing == False)).all()
            )

    def test_older_running_task_counts_before_pagination(self):
        from app.services.activity_service import list_activities

        a = self.add_audio(self.root_path / "one.wav", root_id=None)
        with Session(self.engine) as s:
            s.add(AITask(audio_id=a.id, task_type="analyze", status="running"))
            s.add_all([AITask(audio_id=a.id, task_type="transcribe", status="done") for _ in range(41)])
            s.commit()
            feed = list_activities(s)
            assert feed["active_count"] == 1 and feed["items"][0]["status"] == "running"

    def test_diagnostic_zip_excludes_supervisor_exceptions(self, monkeypatch):
        import asyncio
        import zipfile

        from app import worker_supervisor as supervisor
        from app.services import archive_service as archive

        monkeypatch.setattr(supervisor, "_states", {})

        async def fail_one():
            i = 0

            async def step():
                nonlocal i
                i += 1
                if i == 1:
                    raise ValueError(str(self.root_path / "simulated"))
                else:
                    raise asyncio.CancelledError

            try:
                await supervisor.run_supervised_loop("agent", step, poll_interval=0, failure_backoff=0)
            except asyncio.CancelledError:
                pass

        asyncio.run(fail_one())
        with Session(self.engine) as s:
            res = archive.create_diagnostic_bundle(s)
            with zipfile.ZipFile(archive.ARCHIVES_DIR / res["file_name"]) as z:
                bundle = json.loads(z.read("diagnostic.json"))
        assert (
            str(self.root_path) not in json.dumps(bundle)
            and "last_error" not in bundle["worker_state"]["agent"]
        )

    def test_old_plan_cannot_follow_a_reused_audio_id(self):
        from app import agent_tasks

        first = self.add_audio(self.root_path / "first.wav", root_id=None)
        headers = self.auth_headers(include_client=True)
        c = self.client.post(
            "/agent/conversations",
            json={**self.conversation_params({"kind": "audio", "audio_id": first.id})},
            headers=headers,
        ).json()
        r = self.client.post(
            f"/agent/conversations/{c['id']}/runs",
            json={"expected_scope_revision": c["scope_revision"], "content": "fixture"},
            headers=headers,
        ).json()
        with Session(self.engine) as s:
            assert agent_tasks.claim_next_pending_agent_run(s).id == r["id"]
        msg = {
            "tool_calls": [
                {
                    "function": {
                        "name": "propose_update_metadata",
                        "arguments": json.dumps({"audio_id": first.id, "is_favorite": True}),
                    }
                }
            ]
        }
        agent_tasks._publish_response(r["id"], msg, [], frozenset([first.id]), c["id"])
        plan = self.client.get(f"/agent/runs/{r['id']}", headers=headers).json()["operation_plan"]
        deleted = self.client.request("DELETE", f"/audio-items/{first.id}", json=self.deletion_params(f"/audio-items/{first.id}"), headers=headers)
        second = self.add_audio(self.root_path / "second.wav", root_id=None)
        result = self.client.post(
            f"/agent/operation-plans/{plan['id']}/approve",
            json={"fingerprint": plan["fingerprint"]},
            headers=headers,
        )
        with Session(self.engine) as s:
            assert (
                deleted.status_code == 200
                and first.id != second.id
                and result.status_code == 409
                and not s.get(AudioItem, second.id).is_favorite
            )

    def test_citation_invalidates_only_for_its_evidence_fields(self):
        from app import agent_tasks

        a = self.add_audio(self.root_path / "a.wav", root_id=None)
        scope = AgentScope(kind="audio", audio_id=a.id)
        with Session(self.engine) as s:
            audio_service.update_audio_item(s, a.id, {"title_user": "titleA"})
            c = agent_service.create_conversation(s, confirmed_conversation(s, scope))
            agent_service.create_run(s, c["id"], AgentRunCreate(expected_scope_revision=c["scope_revision"], content="titleA"))
            rid = agent_tasks.claim_next_pending_agent_run(s).id
            result = retrieval_service.search_segments(s, "titleA", scope)
            _, sources = agent_tasks._source_prompt(result["items"], 24000)
        agent_tasks._publish_response(rid, {"content": "fixture [C1]"}, sources, frozenset([a.id]), c["id"])
        with Session(self.engine) as s:
            audio_service.update_audio_item(s, a.id, {"album_user": "unrelated"})
            assert agent_service.get_run(s, rid)["message"]["citations"]
            audio_service.update_audio_item(s, a.id, {"title_user": "titleB"})
        with Session(self.engine) as s:
            msg = agent_service.get_run(s, rid)["message"]
            assert msg["content"] == agent_service.UNCITED_ANSWER and not msg["citations"]

    def test_patch_is_conditional_and_per_field(self):
        audio = self.add_audio(self.root_path / "sample.wav", root_id=None)

        def patch(key, value):
            return self.client.request(
                "PATCH",
                f"/audio-items/{audio.id}",
                headers=self.auth_headers(include_client=True),
                json={"media_version": audio.media_version, "changes": {key: value}, "expected": {key: ""}},
            )

        assert patch("description_user", "A").status_code == 200
        assert patch("title_user", "B").json()["description_user"] == "A"
        assert patch("title_user", "C").status_code == 409

    @pytest.mark.parametrize("when", ["queued", "running", "same_path", "identical"])
    def test_media_version(self, when):
        from app import task_handlers, task_repository
        from app.services.errors import ServiceError

        root = self.add_library_root(self.root_path / "media")
        audio = self.add_audio(self.root_path / "media" / "one.wav", root_id=root.id)
        replacement = self.root_path / "media" / "two.wav"
        replacement.write_bytes(
            b"new" if when != "identical" else (self.root_path / "media" / "one.wav").read_bytes()
        )
        with Session(self.engine) as s:
            task_repository.create_task(s, audio.id, "transcribe")
            snapshot = task_repository._snapshot_task(task_repository.claim_next_pending_task(s))
            if when != "queued":
                task_handlers._prepare_transcription(snapshot, self.root_path)
            if when == "same_path":
                (self.root_path / "media" / "one.wav").write_bytes(b"replacement")
            else:
                audio_service.relocate_audio_item(s, audio.id, str(replacement), **self.location_params(audio.id))

            def publish():
                task_handlers._publish_transcript(snapshot, {"provider": "external"}, {"full_text": str(1)})

            if when == "identical":
                publish()
            else:
                with pytest.raises(ServiceError) as stale:
                    if when == "queued":
                        task_handlers._prepare_transcription(snapshot, self.root_path)
                    else:
                        publish()
                assert stale.value.code == "audio.media_changed"

    def test_queued_analysis_rejects_reconfigured_provider(self):
        from app import task_handlers, task_repository
        from app.models import Setting
        from app.services import ai_service
        from app.services.errors import ServiceError

        audio = self.add_audio(self.root_path / "one.wav", root_id=None)
        self.add_setting("llm.endpoint", "http://127.0.0.1:8010")
        self.add_setting("llm.model_name", "fixture")
        with Session(self.engine) as s:
            from app.modules.jobs import analysis

            ai_service.enqueue_analyze(s, audio.id, analysis.preview(s, audio.id, audio.media_version)["fingerprint"])
            task = task_repository._snapshot_task(task_repository.claim_next_pending_task(s))
            s.get(Setting, "llm.endpoint").value = "http://127.0.0.1:8011"
            s.commit()
        with pytest.raises(ServiceError) as error:
            task_handlers._prepare_analysis(task)
        assert error.value.code == "ai.provider_changed"

    @pytest.mark.parametrize("size", [500, 501, 10000])
    def test_batch_is_frozen_and_replay_safe(self, size):
        from sqlalchemy import insert

        self.add_setting("llm.endpoint", "http://127.0.0.1:8010")
        self.add_setting("llm.model_name", "fixture")
        headers = self.auth_headers(include_client=True)
        with Session(self.engine) as s:
            s.execute(
                insert(AudioItem),
                [
                    {"file_name": f"{idx}.wav", "file_path": str(self.root_path / f"{idx}.wav")}
                    for idx in range(size)
                ],
            )
            s.commit()
        plan = self.client.post("/task-batches/preview", json={"result_revision": self.result_revision(), "kind": "analyze"}, headers=headers).json()
        assert plan["count"] == size
        self.add_audio(self.root_path / "extra.wav", root_id=None)
        route = f"/task-batches/{plan['batch_id']}/submit"
        first = self.client.post(route, headers=headers).json()
        assert first["created"] == size and not first["errors"]
        assert self.client.post(route, headers=headers).json() == first

    def test_credentials_and_consent_are_bound_to_address(self):
        from app.models import Setting
        from tests.test_settings_service import llm_values

        headers = self.auth_headers(include_client=True)
        endpoint = "https://one.example.test"
        values = llm_values(
            **{"llm.endpoint": endpoint, "llm.allow_remote_endpoint": "true", "llm.api_key": str(123)}
        )

        def save(approved, credential):
            return self.client.put(
                "/settings/llm",
                json={"expected_revision": self.client.get("/settings/llm", headers=headers).json()["revision"], "values": values, "approved_endpoint": approved, "credential": credential},
                headers=headers,
            )

        assert self.put_setting("llm.endpoint", endpoint).status_code == 400
        saved = save(endpoint, "replace")
        assert saved.status_code == 200 and not any(row["key"] == "llm.api_key" for row in saved.json()["items"])
        values["llm.endpoint"] = "https://two.example.test"
        assert save(endpoint, "keep").status_code == 400
        values["llm.allow_remote_endpoint"] = "false"
        assert save(None, "keep").status_code == 200
        with Session(self.engine) as s:
            assert not s.get(Setting, "llm.api_key").value

    def test_batch_rechecks_provider_and_keeps_partial_results(self, monkeypatch):
        from app.models import Setting
        from app.modules.jobs import batches
        from app.schemas import BatchPreviewRequest
        from app.services import audio_task_service

        self.add_setting("llm.endpoint", "http://127.0.0.1:8001")
        self.add_setting("llm.model_name", "fixture")
        first = self.add_audio(self.root_path / "one.wav", root_id=None)
        second = self.add_audio(self.root_path / "two.wav", root_id=None)
        monkeypatch.setattr(batches, "PAGE", 1)
        original = batches._stage_page

        def interrupt(session, batch, rows, payload):
            if rows[0].audio_id == second.id:
                raise RuntimeError("interrupted")
            original(session, batch, rows, payload)

        with Session(self.engine) as session:
            plan = audio_task_service.preview_batch(session, BatchPreviewRequest(kind="analyze", result_revision=self.result_revision()))
            monkeypatch.setattr(batches, "_stage_page", interrupt)
            with pytest.raises(RuntimeError):
                batches.submit(session, plan["batch_id"])
        with Session(self.engine) as session:
            session.get(Setting, "llm.endpoint").value = "http://127.0.0.1:8002"
            session.commit()
            result = batches.submit(session, plan["batch_id"])
            assert result["created"] == 1
            assert result["errors"] == [{"audio_id": second.id, "error": "batch.destination_changed"}]
            assert session.exec(select(AITask.audio_id)).all() == [first.id]

    def test_analysis_preview_does_not_transfer_consent(self):
        from app.models import Setting

        self.add_setting("llm.endpoint", "http://127.0.0.1:8001")
        self.add_setting("llm.model_name", "fixture")
        audio = self.add_audio(self.root_path / "one.wav", root_id=None)
        headers = self.auth_headers(include_client=True)
        url = f"/audio-items/{audio.id}"
        plan = self.client.post(url + "/analysis-preview", headers=headers, params=self.media_params(audio.id)).json()
        with Session(self.engine) as session:
            session.get(Setting, "llm.endpoint").value = "http://127.0.0.1:8002"
            session.commit()
        response = self.client.post(
            url + "/analyze", params={"fingerprint": plan["fingerprint"]}, headers=headers
        )
        assert response.status_code == 409
        with Session(self.engine) as session:
            assert not session.exec(select(AITask)).all()

    def test_scanned_replacement_retires_current_revision_and_preserves_history(self):
        from app import scanner
        from app.models import Transcript

        library = self.root_path / "media"
        root = self.add_library_root(library)
        path = library / "one.wav"
        path.write_bytes(bytes(10))
        with Session(self.engine) as session:
            scanner.scan_library_root(session, root.id)
            audio = session.exec(select(AudioItem)).one()
            original = audio.media_version
            revision = revisions.create_transcript_revision(
                session,
                audio,
                language=None,
                full_text=str(1),
                model_name=None,
                segments=[],
                source_type="manual",
            )
            session.commit()
            path.write_bytes(bytes(20))
            scanner.scan_library_root(session, root.id)
            session.refresh(audio)
            assert audio.media_version != original
            assert audio.transcript_status == "none"
            session.refresh(revision)
            assert not revision.is_current and revision.media_version == original
            next_revision = revisions.create_transcript_revision(
                session,
                audio,
                language=None,
                full_text=str(2),
                model_name=None,
                segments=[],
                source_type="manual",
            )
            assert next_revision.revision_number == 2
            assert len(session.exec(select(Transcript)).all()) == 2

    def test_cancel_missing_reconciliation_rolls_back_the_set_update(self):
        from app.scan_reconciler import missing_candidates, reconcile_missing_items

        root = self.add_library_root(self.root_path / "media")
        audio = self.add_audio(self.root_path / "media" / "absent.wav", root_id=root.id)
        checks = iter([False, True])
        with Session(self.engine) as session:
            assert reconcile_missing_items(
                session, root_id=root.id, candidates=missing_candidates(session, root.id), should_cancel=lambda _: next(checks)
            ) == (0, True)
            session.rollback()
            assert not session.get(AudioItem, audio.id).is_missing

    def test_refresh_removes_only_documents_for_the_affected_audio(self):
        from sqlalchemy import text

        first = self.add_audio(self.root_path / "a.wav", root_id=None)
        second = self.add_audio(self.root_path / "b.wav", root_id=None)
        with Session(self.engine) as session:
            stage_index_refresh(session, [first.id, second.id])
            session.commit()
            revisions.create_transcript_revision(
                session,
                session.get(AudioItem, first.id),
                language=None,
                full_text=str(1),
                model_name=None,
                source_type="manual",
                segments=[
                    {"segment_index": i, "start_seconds": i, "end_seconds": i + 1, "text": str(i)}
                    for i in range(4)
                ],
            )
            session.commit()

            def read_ids():
                return list(
                    session.execute(
                        text("SELECT audio_id, rowid FROM segment_search_index ORDER BY audio_id,rowid")
                    )
                )

            original = read_ids()
            assert len(original) == 5 and original[-1] == (second.id, -second.id)
            revisions.create_transcript_revision(
                session,
                session.get(AudioItem, first.id),
                language=None,
                full_text=str(2),
                model_name=None,
                source_type="manual",
                segments=[],
            )
            session.commit()
            assert read_ids() == [(first.id, -first.id), (second.id, -second.id)]
            assert (
                list(
                    session.execute(text("SELECT audio_id,doc_id FROM segment_index_rows ORDER BY audio_id"))
                )
                == read_ids()
            )
