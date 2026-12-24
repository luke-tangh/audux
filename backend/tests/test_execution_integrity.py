"""End-to-end admission, stale edits and resource bounds on synthetic media."""

import asyncio
import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from app import db, provider_runtime, scan_reconciler, scanner, tasks
from app import organization_tasks as worker
from app.models import (
    AgentConversation,
    AgentRun,
    AgentScopeMember,
    AITask,
    AudioItem,
    AudioTag,
    OrganizationRun,
    Playlist,
    PlaylistItem,
    SavedView,
    Tag,
    TaskBatch,
    TranscriptChapter,
)
from app.schemas import (
    AgentScope,
    OrganizationRunApply,
    OrganizationRunCreate,
    SavedViewQuery,
)
from app.services import (
    activity_service,
    media_paths,
    tag_service,
)
from app.services import (
    agent_operation_service as operations,
)
from app.services import (
    agent_service as agent,
)
from app.services import (
    archive_service as archive,
)
from app.services import (
    audio_media_service as media,
)
from app.services import (
    backup_service as backups,
)
from app.services import (
    organization_run_service as runs,
)
from app.services import (
    saved_view_service as views,
)
from app.services.errors import ServiceError
from sqlmodel import Session, SQLModel, create_engine, select
from tests.test_confirmed_inputs import tone
from tests.test_workflow_boundaries import WorkflowFixture


class TestExecutionIntegrity(WorkflowFixture):
    def replace_media(self):
        tone(self.path, 5)
        with Session(self.engine) as s:
            scanner.scan_library_root(s, self.root_id)

    @pytest.mark.parametrize("kind", ["audio", "selection", "library"])
    def test_first_question_requires_the_visible_scope(self, kind):
        scope = {"kind": kind}
        if kind == "audio":
            scope["audio_id"] = self.aid
        if kind == "selection":
            scope["audio_ids"] = [self.aid]
        displayed = self.conversation_params(scope)
        self.replace_media()
        url = "/agent/conversations"
        assert (
            self.client.post(url, headers=self.headers, json=displayed).status_code
            == 409
        )
        with Session(self.engine) as s:
            assert not s.exec(select(AgentConversation)).first()
            assert not s.exec(select(AgentRun)).first()
        fresh = self.conversation_params(scope)
        assert fresh != displayed
        assert (
            self.client.post(url, headers=self.headers, json=fresh).status_code == 200
        )

    @pytest.mark.parametrize(
        "field", ["tag_ids", "excluded_tag_ids", "library_root_id"]
    )
    def test_invalid_filters_do_not_expand_execution_scope(self, field):
        with Session(self.engine) as s:
            tag = Tag(name="sample")
            s.add(tag)
            s.flush()
            s.add(AudioTag(tag_id=tag.id, audio_id=self.aid))
            rule = {field: 999999 if field == "library_root_id" else [tag.id]}
            query = views.encode_saved_view_query(SavedViewQuery(**rule))
            view = SavedView(name="view", query_json=query)
            playlist = Playlist(
                name="list", kind="smart", query_json=query, query_schema_version=1
            )
            s.add_all([view, playlist])
            s.commit()
            scopes = [
                AgentScope(kind="saved_view", saved_view_id=view.id),
                AgentScope(kind="playlist", playlist_id=playlist.id),
            ]
            pid = playlist.id
            from app.services import deletion_preview
            tag_service.delete_tag(s, tag.id, force=True, expected_revision=deletion_preview.tag(s, tag.id)["revision"])
            for scope in scopes:
                with pytest.raises(ServiceError) as invalid:
                    agent.preview_scope(s, scope)
                assert invalid.value.code == "scope.invalid_references"
                with pytest.raises(ServiceError):
                    runs.preview_run(s, OrganizationRunCreate(scope=scope))
        response = self.client.post(
            "/task-batches/preview",
            headers=self.headers,
            json={"result_revision": self.result_revision(), "kind": "transcribe", "playlist_id": pid},
        )
        assert response.status_code == 409
        saved = self.client.post(
            "/task-batches/preview",
            headers=self.headers,
            json={"result_revision": self.result_revision(), "kind": "transcribe", "saved_view_id": scopes[0].saved_view_id},
        )
        assert saved.status_code == 409

    def test_saved_view_rechecks_references_at_approval(self):
        rid = self.agent_run()
        with Session(self.engine) as s:
            tag = Tag(name="sample")
            s.add(tag)
            s.commit()
            proposal = {
                "tool_name": "create_saved_view",
                "arguments": {"name": "view", "query": {"tag_ids": [tag.id]}},
            }
            plan = operations.create_plan_from_proposals(s, rid, [proposal])
            from app.services import deletion_preview
            tag_service.delete_tag(s, tag.id, expected_revision=deletion_preview.tag(s, tag.id)["revision"])
            with pytest.raises(ServiceError) as stale:
                operations.approve_and_execute(s, plan["id"], plan["fingerprint"])
            assert stale.value.code == "agent.operation_target_stale"
            assert not views.list_saved_views(s)

    @pytest.mark.parametrize("organize", [True, False])
    def test_one_approval_one_model_call_even_after_completion(
        self, monkeypatch, organize
    ):
        self.segment()
        calls = []

        async def complete(**kwargs):
            calls.append(True)
            return {
                "choices": [
                    {"message": {"content": json.dumps({"description": str(4)})}}
                ]
            }

        monkeypatch.setattr(provider_runtime, "call_openai_compatible_chat", complete)
        if organize:
            url = "/organization-runs"
            preview = self.client.post(
                url + "/preview", headers=self.headers, json={}
            ).json()
            kwargs = {"json": {"preview_fingerprint": preview["fingerprint"]}}
        else:
            url = self.url + "/analyze"
            preview = self.client.post(
                self.url + "/analysis-preview",
                headers=self.headers,
                params=self.media_params(self.aid),
            ).json()
            kwargs = {"params": {"fingerprint": preview["fingerprint"]}}
        result = self.client.post(url, headers=self.headers, **kwargs)
        assert result.status_code == 200
        if organize:
            with Session(self.engine) as s:
                assert worker.claim_next_pending_run(s).id == result.json()["id"]
            asyncio.run(worker.execute_run(result.json()["id"]))
        else:
            asyncio.run(tasks._worker_iteration())
        assert self.client.post(url, headers=self.headers, **kwargs).status_code == 409
        assert calls == [True]

    def test_dispatched_upload_cannot_be_recreated_by_an_old_confirmation(self):
        body = {"options": {"transcribe_missing": True, "generate_tags": False}}
        url = "/organization-runs"
        preview = self.client.post(
            url + "/preview", headers=self.headers, json=body
        ).json()
        body["preview_fingerprint"] = preview["fingerprint"]
        rid = self.client.post(url, headers=self.headers, json=body).json()["id"]
        with Session(self.engine) as s:
            assert worker.claim_next_pending_run(s).id == rid
        tid = self.attach(rid)
        self.cancel(rid)
        assert self.client.post(url, headers=self.headers, json=body).status_code == 409
        with Session(self.engine) as s:
            task = s.exec(select(AITask)).one()
            assert task.id == tid and task.status == "canceled"

    def test_retry_receipts_are_scoped_and_expire(self):
        self.segment()
        a, b = self.organize(claim=False), self.organize(claim=False)
        with Session(self.engine) as s:
            for rid in (a, b):
                runs.cancel_run(s, rid, expected_attempt=1)
            receipt = runs.preview_retry(s, a)["fingerprint"]
            with pytest.raises(ServiceError):
                runs.retry_run(s, b, fingerprint=receipt)
            s.rollback()
            expired = runs.preview_retry(s, b)["fingerprint"]
            s.get(TaskBatch, expired).created_at = 1
            s.commit()
            with pytest.raises(ServiceError):
                runs.retry_run(s, b, fingerprint=expired)
            s.rollback()
            assert runs.retry_run(s, a, fingerprint=receipt)["status"] == "pending"

    def test_restore_rejects_changed_snapshot_and_keeps_original_manifest(
        self, monkeypatch
    ):
        for module in (db, backups):
            monkeypatch.setattr(module, "BACKUPS_DIR", self.root_path / "snapshots")
        for name in ("PENDING_RESTORE_PATH", "RESTORE_RESULT_PATH"):
            monkeypatch.setattr(backups, name, self.root_path / name)
        with Session(self.engine) as s:
            a = backups.create_database_backup(s, "A")
            item = s.get(AudioItem, self.aid)
            item.title_user = "B"
            s.commit()
            b = backups.create_database_backup(s, "B")
            shown = backups.restore_preflight(s, a["id"])["backup"]
            assert a["sha256"] != b["sha256"] and a["size_bytes"] == b["size_bytes"]
            with pytest.raises(ServiceError):
                backups.schedule_database_restore(s, a["id"], b["sha256"])
            target = backups.BACKUPS_DIR / a["id"]
            shutil.copyfile(backups.BACKUPS_DIR / b["id"], target)
            with pytest.raises(ServiceError):
                backups.schedule_database_restore(s, a["id"], shown["sha256"])
            assert backups._read_manifest(target)["sha256"] == shown["sha256"]
            assert not backups.PENDING_RESTORE_PATH.exists()

    def test_relink_round_trip_with_nonrepresentable_number(self):
        candidate = self.path.with_name("moved.wav")
        self.path.rename(candidate)
        stamp = 1760000000123456789
        os.utime(candidate, ns=(stamp, stamp))
        url = f"/library-health/audio/{self.aid}/relink"
        body = {"candidate_path": str(candidate)}
        preview = self.client.post(
            url + "-preview", headers=self.headers, json=body
        ).json()
        body.update(preview["confirmation"])
        assert body["expected_mtime_ns"] == str(stamp)
        os.utime(candidate, ns=(stamp + 1, stamp + 1))
        assert self.client.post(url, headers=self.headers, json=body).status_code == 409
        os.utime(candidate, ns=(stamp, stamp))
        assert self.client.post(url, headers=self.headers, json=body).status_code == 200

    def test_stale_cover_and_tag_requests_cannot_mutate_current_recording(
        self, monkeypatch
    ):
        for module in (media, media_paths):
            monkeypatch.setattr(module, "COVERS_DIR", self.root_path / "covers")

        def upload(params, value):
            return self.client.post(
                self.url + "/cover",
                headers=self.headers,
                params=params,
                files={"file": ("image.png", bytes([value]), "image/png")},
            )

        assert upload(self.cover_params(self.aid), 1).status_code == 200
        old = self.cover_params(self.aid)
        current = upload(old, 2).json()
        assert (
            self.client.request(
                "DELETE", self.url + "/cover", headers=self.headers, params=old
            ).status_code
            == 409
        )
        assert upload(old, 3).status_code == 409
        assert Path(current["cover_path"]).read_bytes() == bytes([2])
        shown = self.cover_params(self.aid)
        self.replace_media()
        assert upload(shown, 4).status_code == 409
        stale = {"tags": ["test"], "media_version": shown["media_version"]}
        assert (
            self.client.post(
                self.url + "/tags", headers=self.headers, json=stale
            ).status_code
            == 409
        )
        batch = self.client.post(
            "/audio-items/batch/organize",
            headers=self.headers,
            json={
                "audio_ids": [self.aid],
                "media_versions": {self.aid: shown["media_version"]},
                "action": "add_tags",
                "tag_names": ["test"],
            },
        )
        assert batch.status_code == 409
        with Session(self.engine) as s:
            assert not s.exec(select(AudioTag)).first()

    def test_user_cover_wins_during_extraction(self, monkeypatch):
        directory = self.root_path / "covers"
        for module in (media, media_paths):
            monkeypatch.setattr(module, "COVERS_DIR", directory)
        staged = directory / "embedded.png"

        def extract(path, audio_id):
            response = self.client.post(
                self.url + "/cover",
                headers=self.headers,
                params=self.cover_params(audio_id),
                files={"file": ("file.png", bytes([1]), "image/png")},
            )
            assert response.status_code == 200
            staged.write_bytes(bytes([2]))
            return {"cover_path": str(staged), "cover_source": "embedded"}

        monkeypatch.setattr(scan_reconciler, "extract_embedded_cover", extract)
        with Session(self.engine) as s:
            scanner.scan_library_root(s, self.root_id)
        with Session(self.engine) as s:
            item = s.get(AudioItem, self.aid)
            assert item.cover_source == "user" and Path(
                item.cover_path
            ).read_bytes() == bytes([1])
            assert not staged.exists()

    def test_edit_delete_merge_and_issue_changes_compare_visible_versions(self):
        result = self.client.post(
            self.url + "/transcript",
            headers=self.headers,
            json={
                **self.transcript_target(self.aid),
                "full_text": str(3),
                "segments": [
                    dict(segment_index=0, start_seconds=0, end_seconds=3, text=str(3))
                ],
            },
        ).json()
        rev = result["transcript"]["id"]
        uri = self.url + "/transcript/chapters"

        def add(title):
            return self.client.post(
                uri,
                headers=self.headers,
                json=dict(
                    expected_revision_id=rev,
                    title=title,
                    start_seconds=0,
                    end_seconds=0.5,
                ),
            ).json()

        a, b = add("a"), add("b")
        target = f"{uri}/{a['id']}"
        old = dict(expected_revision_id=rev, expected_updated_at=a["updated_at"])
        edit = self.client.request(
            "PATCH", target, headers=self.headers, json={**old, "title": "new"}
        )
        assert edit.status_code == 200
        for method in ("PATCH", "DELETE"):
            assert (
                self.client.request(
                    method, target, headers=self.headers, json=old
                ).status_code
                == 409
            )
        versions = {row["id"]: row["updated_at"] for row in (a, b)}
        merge = {"expected_revision_id": rev, "chapter_versions": versions}
        assert (
            self.client.post(
                uri + "/merge", headers=self.headers, json=merge
            ).status_code
            == 409
        )
        versions.pop(b["id"])
        assert (
            self.client.post(
                uri + "/merge", headers=self.headers, json=merge
            ).status_code
            == 422
        )
        with Session(self.engine) as s:
            assert s.get(TranscriptChapter, a["id"]).title == "new"
        issue = result["issues"][0]
        url = f"{self.url}/transcript/issues/{issue['id']}"
        close = dict(
            expected_revision_id=rev,
            expected_updated_at=issue["updated_at"],
            status="dismissed",
            closed_reason="reviewed",
        )
        updated = self.client.request("PATCH", url, headers=self.headers, json=close)
        assert updated.status_code == 200
        assert (
            self.client.request(
                "PATCH", url, headers=self.headers, json=close
            ).status_code
            == 409
        )
        self.segment()
        close.update(expected_updated_at=updated.json()["updated_at"], status="open")
        assert (
            self.client.request(
                "PATCH", url, headers=self.headers, json=close
            ).status_code
            == 409
        )

    def test_late_cancel_cannot_stop_the_next_attempt(self):
        tid = self.enqueue()
        url = f"/ai-tasks/{tid}"

        def cancel():
            return self.client.post(
                url + "/cancel", headers=self.headers, params={"expected_attempt": 0}
            )

        assert cancel().status_code == 200
        assert (
            self.client.post(
                url + "/retry",
                headers=self.headers,
                params={**self.upload_params(task_id=tid), "expected_attempt": 0},
            ).status_code
            == 200
        )
        assert cancel().status_code == 409
        with Session(self.engine) as s:
            assert (
                s.get(AITask, tid).status
                == s.get(AudioItem, self.aid).transcript_status
                == "pending"
            )

    def test_range_response_validates_the_actual_open_file(self, monkeypatch):
        old = self.media_params(self.aid)
        headers = {**self.headers, "Range": "bytes=44-55"}
        url = self.url + "/file"
        assert self.client.get(url, headers=headers, params=old).content == bytes(12)
        head = self.client.request("HEAD", url, headers=headers, params=old)
        assert (
            head.status_code == 206
            and not head.content
            and head.headers["content-length"] == "12"
        )
        multiple = self.client.get(
            url, params=old, headers={**self.headers, "Range": "bytes=0-1,5-8"}
        )
        assert (
            multiple.status_code == 206
            and "multipart" in multiple.headers["content-type"]
        )
        original = media.get_audio_file_response

        def replace(*args, **kwargs):
            response = original(*args, **kwargs)
            tmp = self.path.with_name("other.wav")
            tone(tmp, 7)
            tmp.replace(self.path)
            return response

        monkeypatch.setattr(media, "get_audio_file_response", replace)
        assert self.client.get(url, headers=headers, params=old).status_code == 409

    def test_evidence_reads_only_requested_pairs_including_unpublished_citations(self):
        for i in range(1, 20):
            self.add_audio(self.path.with_name(f"{i}.wav"), root_id=self.root_id)
        with Session(self.engine) as s:
            from app.schemas import AgentRunCreate
            from tests.api_test_support import confirmed_conversation

            c = agent.create_conversation(s, confirmed_conversation(s))
            expected, citations = set(), []
            for aid in s.exec(select(AudioItem.id)).all():
                rid = agent.create_run(
                    s,
                    c["id"],
                    AgentRunCreate(
                        content=str(1), expected_scope_revision=c["scope_revision"]
                    ),
                )["id"]
                agent.cancel_run(s, rid)
                expected.add((rid, aid))
                citations.append(
                    SimpleNamespace(
                        run_id=rid, audio_id=aid, transcript_id=None, segment_id=None
                    )
                )
            assert len(s.exec(select(AgentScopeMember)).all()) == 400
            assert agent._evidence(s, citations)[0] == expected

    def test_last_apply_closes_review_preserving_counts(self, monkeypatch):
        sid = self.segment()
        rid, rows = self.generate(
            monkeypatch, {"description": {"text": str(4), "segment_ids": [sid]}}
        )
        assert self.decide(rows[0]["id"]).status_code == 200
        with Session(self.engine) as s:
            result = runs.apply_run(
                s, rid, OrganizationRunApply(**self.review_params(rid))
            )
            assert result["status"] == "done" and result["current_stage"] == "verify"
            review = next(step for step in result["steps"] if step["stage"] == "review")
            assert (
                review["status"] == "done"
                and review["finished_at"]
                and review["processed_count"] == 1
            )

    def test_one_playlist_membership_per_plan(self):
        rid = self.agent_run()
        with Session(self.engine) as s:
            playlist = Playlist(name="test")
            s.add(playlist)
            s.commit()
            action = dict(
                tool_name="add_to_playlist",
                arguments=dict(playlist_id=playlist.id, audio_ids=[self.aid]),
            )
            plan = operations.create_plan_from_proposals(s, rid, [action, action])
            assert len(plan["items"]) == 1
            operations.approve_and_execute(s, plan["id"], plan["fingerprint"])
            assert s.exec(select(PlaylistItem)).one().audio_id == self.aid

    def test_imported_run_cannot_offer_or_accept_retry(self, monkeypatch):
        self.segment()
        rid = self.organize(claim=False)
        monkeypatch.setattr(archive, "ARCHIVES_DIR", self.root_path / "archives")
        monkeypatch.setattr(archive, "IMPORTS_DIR", self.root_path / "imports")
        with Session(self.engine) as s:
            info = archive.create_archive(s)
        data = (archive.ARCHIVES_DIR / info["file_name"]).read_bytes()
        fresh = create_engine("sqlite://")
        SQLModel.metadata.create_all(fresh)
        db.create_current_schema_objects(fresh)
        with Session(fresh) as s:
            plan = archive.import_dry_run(s, data)
            archive.execute_import(s, plan["archive_id"], plan["fingerprint"])
            assert not runs.get_run_status(s, rid)["can_retry"]
            assert not next(
                row
                for row in activity_service.list_activities(s)["items"]
                if row["source"] == "organization"
            )["can_retry"]
            with pytest.raises(ServiceError):
                runs.preview_retry(s, rid)
            with pytest.raises(ServiceError):
                runs.retry_run(s, rid, fingerprint="0" * 64)
            s.rollback()
            assert s.get(OrganizationRun, rid).status == "failed"
        fresh.dispose()
