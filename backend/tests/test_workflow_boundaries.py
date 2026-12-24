"""Cross-window and recovery boundaries exercised with the production SQLite services."""

import asyncio
import json
from contextlib import closing

import pytest
from sqlalchemy import event, insert
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from app import (
    agent_tasks,
    db,
    organization_tasks as worker,
    provider_runtime,
    task_handlers,
    tasks,
)
from app.models import (
    AITask,
    AgentConversation,
    AgentRun,
    AudioItem,
    AudioTag,
    OrganizationProposal,
    OrganizationRun,
    OrganizationRunTarget,
    OrganizationTask,
    Setting,
    Tag,
    Transcript,
    TranscriptChapter,
    TranscriptSegment,
)
from app.schemas import (
    AgentConversationUpdate,
    AgentRunCreate,
    AgentScope,
    OrganizationRunApply,
    OrganizationRunCreate,
    OrganizationRunOptions,
)
from app.services import (
    agent_operation_service as operations,
    agent_service as agent,
    audio_service,
    backup_service as backups,
    organization_run_service as runs,
)
from app.services.errors import ServiceError
from tests.api_test_support import confirmed_organization
from tests.test_confirmed_inputs import ConfirmedInputsFixture, tone
from tests.test_settings_service import asr_values, update_settings_section
from tests.api_test_support import confirmed_conversation


class WorkflowFixture(ConfirmedInputsFixture):
    def enqueue(self):
        result = self.client.post(
            self.url + "/transcribe",
            headers=self.headers,
            params=self.upload_params(audio_id=self.aid),
        )
        assert result.status_code == 200
        return result.json()["id"]

    def organize(self, upload=False, *, claim=True):
        with Session(self.engine) as s:
            options = OrganizationRunOptions(
                transcribe_missing=upload, generate_tags=False
            )
            run = runs.create_run(
                s, confirmed_organization(s, OrganizationRunCreate(options=options))
            )
            if claim:
                assert worker.claim_next_pending_run(s).id == run["id"]
            return run["id"]

    def attach(self, rid):
        worker._preflight_batch(rid, 0, 0, 0)
        ids = worker._prepare_transcriptions(rid, True)
        return worker._attach_tasks(rid, tuple(ids))[0]

    def cancel(self, rid):
        with Session(self.engine) as s:
            runs.cancel_run(s, rid, expected_attempt=runs.get_run_status(s, rid)['attempt'])
        worker._finish(rid, "canceled")

    def restart(self, rid):
        with Session(self.engine) as s:
            preview = runs.preview_retry(s, rid)
            assert not preview["resume_review"]
            return runs.retry_run(
                s, rid, fingerprint=preview["fingerprint"], overview=True
            )

    def segment(self):
        response = self.client.post(
            self.url + "/transcript",
            headers=self.headers,
            json={
                **self.transcript_target(self.aid),
                "full_text": str(11),
                "segments": [
                    {
                        "segment_index": 0,
                        "start_seconds": 0,
                        "end_seconds": 0.5,
                        "text": str(11),
                    }
                ],
            },
        )
        return response.json()["segments"][0]["id"]

    def generate(self, monkeypatch, data):
        async def complete(**kwargs):
            return {"choices": [{"message": {"content": json.dumps(data)}}]}

        monkeypatch.setattr(provider_runtime, "call_openai_compatible_chat", complete)
        rid = self.organize()
        asyncio.run(worker.execute_run(rid))
        with Session(self.engine) as s:
            return rid, runs.get_run(s, rid)["proposals"]

    def decide(self, pid, decision="accepted", **options):
        return self.client.request(
            "PATCH",
            f"/organization-proposals/{pid}",
            headers=self.headers,
            json={
                **self.review_params(proposal_id=pid),
                "decision": decision,
                **options,
            },
        )


class TestWorkflowBoundaries(WorkflowFixture):
    @pytest.mark.parametrize("fault", ["normal", "invalid", "io", "missing", "empty"])
    def test_restore_does_not_replay_queue_or_consent(self, monkeypatch, fault):
        for module in (db, backups):
            monkeypatch.setattr(module, "BACKUPS_DIR", self.root_path / "snapshots")
        for name in ("PENDING_RESTORE_PATH", "RESTORE_RESULT_PATH"):
            monkeypatch.setattr(backups, name, self.root_path / name)
        endpoint = "https://asr.example.test/v1"
        values = asr_values(
            **{
                "asr.external.endpoint": endpoint,
                "asr.external.model_name": "fixture",
                "asr.external.allow_remote_endpoint": "true",
            }
        )
        with Session(self.engine) as s:
            update_settings_section(s, "asr", values, approved_endpoint=endpoint)
        task = self.enqueue()
        rid = self.organize(claim=False)
        with Session(self.engine) as s:
            conversation = agent.create_conversation(s, confirmed_conversation(s))
            aid = agent.create_run(
                s,
                conversation["id"],
                AgentRunCreate(
                    content=str(1),
                    expected_scope_revision=conversation["scope_revision"],
                ),
            )["id"]
            snapshot = backups.create_database_backup(s)["id"]
            runs.request_task_cancel(s, task)
            s.commit()
            agent.cancel_run(s, aid)
            runs.cancel_run(s, rid, expected_attempt=1)
            update_settings_section(s, "asr", {**values, "asr.provider": "disabled"})
            check = backups.restore_preflight(s, snapshot)
            assert check["ok"] and check["active_ai_tasks"] == 0
            assert check["snapshot_queue"] == {
                "ai_tasks": 1,
                "agent_runs": 1,
                "organization_runs": 1,
            }
            backups.schedule_database_restore(s, snapshot, check["backup"]["sha256"])
        self.engine.dispose()
        if fault != "normal":
            save_phase = backups._save_restore_phase

            def interrupt(request, phase):
                save_phase(request, phase)
                if phase == "switched":
                    raise SystemExit(17)

            with monkeypatch.context() as patch:
                patch.setattr(backups, "_save_restore_phase", interrupt)
                with pytest.raises(SystemExit):
                    backups.initialize_database_with_pending_restore()
            with closing(db.open_readonly(self.db_path)) as conn:
                assert (
                    conn.execute("SELECT status FROM ai_tasks").fetchone()[0]
                    == "canceled"
                )
            state = backups.PENDING_RESTORE_PATH
            original = state.read_bytes()
            if fault in {"invalid", "io"}:
                with monkeypatch.context() as patch:
                    if fault == "invalid":
                        state.write_text("{")
                    else:
                        patch.setattr(
                            type(state),
                            "read_text",
                            lambda *_a, **_kw: (_ for _ in ()).throw(OSError()),
                        )
                    with pytest.raises(RuntimeError):
                        backups.initialize_database_with_pending_restore()
                assert state.exists()
                state.write_bytes(original)
            else:
                self.db_path.rename(self.root_path / "interrupted.sqlite")
                if fault == "empty":
                    self.db_path.touch()
        backups.initialize_database_with_pending_restore()
        backups.initialize_database_with_pending_restore()
        tasks.recover_interrupted_tasks()
        with Session(self.engine) as s:
            assert s.get(Setting, "asr.external.allow_remote_endpoint").value == "false"
            assert s.get(AudioItem, self.aid).transcript_status == "canceled"
            assert (
                s.get(AITask, task).status
                == s.get(AgentRun, aid).status
                == s.get(OrganizationRun, rid).status
                == "canceled"
            )
            assert tasks.claim_next_pending_task(s) is None
            assert agent_tasks.claim_next_pending_agent_run(s) is None
            assert worker.claim_next_pending_run(s) is None
        with closing(db.open_readonly(backups.BACKUPS_DIR / snapshot)) as source:
            assert (
                source.execute("SELECT status FROM ai_tasks").fetchone()[0] == "pending"
            )

        sent = []

        async def receive(**kwargs):
            sent.append(True)
            return {"full_text": str(2)}

        monkeypatch.setattr(provider_runtime, "transcribe_external_audio", receive)
        asyncio.run(tasks._worker_iteration())
        assert not sent
        with Session(self.engine) as s:
            update_settings_section(s, "asr", values, approved_endpoint=endpoint)
        self.enqueue()
        asyncio.run(tasks._worker_iteration())
        assert sent == [True]

    def test_reattaching_after_restart_preserves_ownership(self):
        rid = self.organize(True)
        task = self.attach(rid)
        tasks.recover_interrupted_tasks()
        runs.recover_interrupted_runs(self.engine)
        assert self.restart(rid)["status"] == "pending"
        with Session(self.engine) as s:
            assert worker.claim_next_pending_run(s).id == rid
        next_task = self.attach(rid)
        assert next_task != task
        self.cancel(rid)
        with Session(self.engine) as s:
            assert s.exec(select(OrganizationTask.owned)).all() == [True, True]
            assert (
                s.get(AITask, task).status
                == s.get(AITask, next_task).status
                == "canceled"
            )
            assert tasks.claim_next_pending_task(s) is None

    @pytest.mark.parametrize("order", [(0, 1), (1, 0)])
    @pytest.mark.parametrize("independent", [True, False])
    def test_cancel_last_consumer_only_for_owned_uploads(self, order, independent):
        user_task = self.enqueue() if independent else None
        jobs = [self.organize(True), self.organize(True)]
        task = self.attach(jobs[0])
        assert self.attach(jobs[1]) == task
        self.cancel(jobs[order[0]])
        with Session(self.engine) as s:
            assert s.get(AITask, task).status == "pending"
        self.cancel(jobs[order[1]])
        with Session(self.engine) as s:
            assert s.get(AITask, task).status == (
                "pending" if independent else "canceled"
            )
            assert not independent or user_task == task

    def test_scope_change_and_membership_drift_block_stale_question(self):
        with Session(self.engine) as s:
            c = agent.create_conversation(
                s,
                confirmed_conversation(s, AgentScope(kind="audio", audio_id=self.aid)),
            )
            broad = agent.update_conversation(
                s,
                c["id"],
                AgentConversationUpdate(
                    scope=AgentScope(), expected_scope_revision=c["scope_revision"],
                    next_scope_revision=agent.preview_scope(s, AgentScope())["scope_revision"]
                ),
            )
        self.add_audio(self.path.with_name("new.wav"), root_id=self.root_id)
        for stale in (c, broad):
            response = self.client.post(
                f"/agent/conversations/{c['id']}/runs",
                headers=self.headers,
                json={
                    "content": str(4),
                    "expected_scope_revision": stale["scope_revision"],
                },
            )
            assert (
                response.status_code == 409
                and response.json()["detail"]["code"] == "agent.scope_changed"
            )
        with Session(self.engine) as s:
            assert not s.exec(select(AgentRun)).all()

    def test_scope_update_takes_writer_before_activity_check(self, monkeypatch):
        with Session(self.engine) as s:
            c = agent.create_conversation(s, confirmed_conversation(s))
            resolve = agent.resolve_scope
            checked = []

            def interleave(session, scope):
                if scope.kind == "audio" and not checked:
                    checked.append(True)
                    with Session(self.engine) as other:
                        other.connection().exec_driver_sql("PRAGMA busy_timeout=1")
                        with pytest.raises(OperationalError, match="locked"):
                            other.connection().exec_driver_sql("BEGIN IMMEDIATE")
                return resolve(session, scope)

            next_revision = agent.preview_scope(s, AgentScope(kind="audio", audio_id=self.aid))["scope_revision"]
            monkeypatch.setattr(agent, "resolve_scope", interleave)
            agent.update_conversation(
                s,
                c["id"],
                AgentConversationUpdate(
                    scope=AgentScope(kind="audio", audio_id=self.aid),
                    expected_scope_revision=c["scope_revision"], next_scope_revision=next_revision,
                ),
            )
            assert checked

    def test_single_record_scope_cannot_propose_library_view(self):
        with Session(self.engine) as s:
            c = agent.create_conversation(
                s,
                confirmed_conversation(s, AgentScope(kind="audio", audio_id=self.aid)),
            )
            rid = agent.create_run(
                s,
                c["id"],
                AgentRunCreate(
                    content=str(1), expected_scope_revision=c["scope_revision"]
                ),
            )["id"]
            with pytest.raises(ServiceError) as exc:
                operations.create_plan_from_proposals(
                    s,
                    rid,
                    [
                        {
                            "tool_name": "create_saved_view",
                            "arguments": {"name": "fixture", "query": {}},
                        }
                    ],
                )
            assert exc.value.code == "agent.scope_violation"

    @pytest.mark.parametrize("changed", [True, False])
    def test_approval_checks_scope_kind_and_export_omits_live_revision(self, changed):
        rid = self.agent_run()
        with Session(self.engine) as s:
            plan = operations.create_plan_from_proposals(
                s,
                rid,
                [
                    {
                        "tool_name": "create_saved_view",
                        "arguments": {"name": "fixture", "query": {}},
                    }
                ],
            )
            run = s.get(AgentRun, rid)
            assert "scope_revision" not in agent.export_conversation(
                s, run.conversation_id
            )
            if changed:
                run.scope_json = json.dumps({"kind": "audio", "audio_id": self.aid})
                s.commit()
                with pytest.raises(ServiceError) as denied:
                    operations.approve_and_execute(s, plan["id"], plan["fingerprint"])
                assert denied.value.code == "agent.scope_violation"
            else:
                result = operations.approve_and_execute(
                    s, plan["id"], plan["fingerprint"]
                )
                assert result["status"] == "done"

    def test_conversation_list_shares_aggregate_without_collecting_ids(
        self, monkeypatch
    ):
        with Session(self.engine) as s:
            s.execute(
                insert(AgentConversation),
                [
                    dict(title=str(i), scope_json='{"kind":"library"}')
                    for i in range(100)
                ],
            )
            s.commit()
            queries = []
            monkeypatch.setattr(
                agent, "resolve_scope", lambda *_: pytest.fail("materialized members")
            )

            def track(conn, cursor, statement, *args):
                if "FROM audio_items" in statement:
                    queries.append(statement)

            event.listen(self.engine, "before_cursor_execute", track)
            try:
                rows = agent.list_conversations(s)
            finally:
                event.remove(self.engine, "before_cursor_execute", track)
            assert len(rows) == 100 and all(r["scope_audio_count"] == 1 for r in rows)
            assert len(queries) == 1 and "count(" in queries[0].lower()

    def test_stale_media_commands_cannot_change_replacement_or_new_revision(self):
        empty = self.transcript_target(self.aid)
        first = self.revision()
        old = {**empty, "expected_revision_id": first["id"]}
        old_transcript = self.deletion_params(self.url + "/transcript")
        old_deletion = self.deletion_params(self.url)

        def write(target):
            return self.client.post(
                self.url + "/transcript",
                headers=self.headers,
                json={**target, "full_text": str(4)},
            ).status_code

        assert write(empty) == 409
        other = self.path.with_name("second.wav")
        tone(other, 7)
        with Session(self.engine) as s:
            audio_service.relocate_audio_item(
                s, self.aid, str(other), **self.location_params(self.aid)
            )
        assert write(empty) == 409
        expected_empty = self.deletion_params(self.url + "/transcript")
        latest = self.revision()
        assert (
            self.client.request(
                "DELETE",
                self.url + "/transcript",
                headers=self.headers,
                json=expected_empty,
            ).status_code
            == 409
        )
        assert write(old) == 409
        for path in (self.url, self.url + "/transcript"):
            assert (
                self.client.request(
                    "DELETE", path, headers=self.headers, json=old_deletion if path == self.url else old_transcript
                ).status_code
                == 409
            )
        with Session(self.engine) as s:
            assert s.get(Transcript, latest["id"]).is_current
            assert len(s.exec(select(Transcript)).all()) == 2
            assert s.get(AudioItem, self.aid) and other.exists()

    def test_acceptance_uses_only_the_current_published_analysis(self):
        self.submit(self.batch("analyze"))
        task = self.claim()
        _, _, source = task_handlers._prepare_analysis(task)
        task_handlers._publish_analysis(
            task, source, json.dumps({"description": str(19), "tags": ["tag"]})
        )
        url = self.url + "/ai-suggestions"
        result = self.client.get(url, headers=self.headers).json()
        base = {k: result[k] for k in ("media_version", "task_id", "attempt")}

        def post(**changes):
            return self.client.post(
                url + "/accept", headers=self.headers, json={**base, **changes}
            ).status_code

        assert post(kind="tags", tags=["other"]) == 409
        assert post(kind="tags", tags=["tag"], attempt=base["attempt"] + 1) == 409
        assert post(kind="tags", tags=["tag"]) == 200
        assert post(kind="description", expected_description="") == 200
        self.revision()
        assert post(kind="description", expected_description=str(19)) == 409
        assert post(kind="tags", tags=["tag"]) == 409
        with Session(self.engine) as s:
            assert len(s.exec(select(AudioTag)).all()) == 1
            assert s.get(AudioItem, self.aid).description_user == str(19)

    def test_retry_resets_review_and_counters_without_discarding_history(self):
        sid = self.segment()
        rid = self.organize()
        worker._preflight_batch(rid, 0, 0, 0)
        with Session(self.engine) as s:
            tid = s.exec(select(OrganizationRunTarget.id)).one()
        _, desc, visible = worker._prepare_prompt(rid, tid, {})
        suggestion = {"corrections": [{"segment_id": sid, "new_text": str(22)}]}
        assert worker._publish_enrichment(rid, tid, suggestion, desc, visible) == 1
        self.cancel(rid)
        with Session(self.engine) as s:
            pid = s.exec(select(OrganizationProposal.id)).one()
        result = self.restart(rid)
        assert result["remote_characters"] == 0 and not result["proposals"]
        assert all(
            step["status"] == "pending" and not step["detail"]
            for step in result["steps"]
        )
        assert self.decide(pid).status_code == 409
        with Session(self.engine) as s:
            with pytest.raises(ServiceError) as closed:
                runs.apply_run(s, rid, OrganizationRunApply(**self.review_params(rid)))
            assert closed.value.code == "organization.review_closed"
            s.rollback()
            assert worker.claim_next_pending_run(s).id == rid
            full = runs.get_run(s, rid)
            assert not full["proposals"] and not full["proposal_counts"]
            assert [row["id"] for row in full["superseded_proposals"]] == [pid]
            assert s.get(OrganizationProposal, pid).status == "superseded"
        worker._preflight_batch(rid, 0, 0, 0)
        assert worker._publish_enrichment(rid, tid, suggestion, desc, visible) == 1
        worker._finish_enrichment_stage(rid, 1, 0)
        with Session(self.engine) as s:
            assert runs.list_proposals(s, rid, 50, 0)["total"] == 1
            assert runs.get_run(s, rid, overview=True)["proposal_counts"] == {
                "pending": 1
            }
        assert self.decide(pid).status_code == 409

    def test_competing_corrections_can_be_switched_but_not_applied_together(
        self, monkeypatch
    ):
        sid = self.segment()
        rid, rows = self.generate(
            monkeypatch,
            {
                "corrections": [
                    {"segment_id": sid, "new_text": str(i)} for i in [22, 33]
                ]
            },
        )
        first, second = [row["id"] for row in rows]
        assert self.decide(first).status_code == 200
        assert self.decide(second).status_code == 409
        assert self.decide(first, "pending").status_code == 200
        assert self.decide(second).status_code == 200
        with Session(self.engine) as s:
            # Defend publication even with conflicting pre-existing approvals.
            s.get(OrganizationProposal, first).status = "accepted"
            s.commit()
            with pytest.raises(ServiceError) as error:
                runs.apply_run(s, rid, OrganizationRunApply(**self.review_params(rid)))
            assert error.value.code == "organization.correction_conflict"
            assert len(s.exec(select(Transcript)).all()) == 1
        assert self.decide(first, "pending").status_code == 200
        with Session(self.engine) as s:
            result = runs.apply_run(
                s, rid, OrganizationRunApply(**self.review_params(rid))
            )
            assert result["proposal_counts"] == {"applied": 1, "stale": 1}
            assert s.exec(
                select(Transcript).where(Transcript.is_current)
            ).one().full_text == str(33)

    def test_invalid_chapters_never_block_valid_suggestions(self, monkeypatch):
        sid = self.segment()

        def chapter(start, end):
            return dict(
                title=str(3), start_seconds=start, end_seconds=end, segment_ids=[sid]
            )

        rid, rows = self.generate(
            monkeypatch,
            {
                "chapters": [
                    chapter(-5, 0.7),
                    chapter(0.5, 7),
                    chapter(0.5, 0.1),
                    chapter(0, "NaN"),
                    chapter(0, 0.7),
                ]
            },
        )
        assert len(rows) == 1
        pid = rows[0]["id"]
        assert self.decide(pid, edited_value=chapter(-5, 0.5)).status_code == 400
        assert self.decide(pid, edited_value=chapter(0, 7)).status_code == 400
        assert self.decide(pid).status_code == 200
        with Session(self.engine) as s:
            s.get(AudioItem, self.aid).duration_seconds = 0.2
            s.commit()
            with pytest.raises(ServiceError) as error:
                runs.apply_run(s, rid, OrganizationRunApply(**self.review_params(rid)))
            assert error.value.code == "organization.chapter_bounds_invalid"
            assert not s.exec(select(TranscriptChapter)).all()
        assert self.decide(pid, "pending").status_code == 200
        assert self.decide(pid, "rejected").status_code == 200

    @pytest.mark.parametrize(
        "kind,key,limit", [("description", "text", 4000), ("tag", "name", 80)]
    )
    def test_accepted_and_persisted_values_are_identical(self, kind, key, limit):
        sid = self.segment()
        rid = self.organize()
        with Session(self.engine) as s:
            row = runs.add_proposal(
                s,
                run_id=rid,
                audio_id=self.aid,
                kind=kind,
                source_transcript_id=s.get(TranscriptSegment, sid).transcript_id,
                source_segment_id=None,
                original_value=None,
                proposed_value={key: str(4)},
                evidence=[],
            )
            pid = row.id
            s.commit()
        worker._finish_enrichment_stage(rid, 1, 0)
        value = "x" * limit
        assert self.decide(pid, edited_value={key: value + "y"}).status_code == 400
        assert self.decide(pid, edited_value={key: value}).status_code == 200
        with Session(self.engine) as s:
            applied = runs.apply_run(
                s, rid, OrganizationRunApply(**self.review_params(rid))
            )["proposals"][0]
            actual = (
                s.exec(select(Tag.name)).one()
                if kind == "tag"
                else s.get(AudioItem, self.aid).description_user
            )
            assert applied["proposed_value"][key] == actual == value

    def test_enrichment_reads_bounded_prefix_and_only_referenced_rows(self):
        sid = self.segment()
        with Session(self.engine) as s:
            rev = s.get(TranscriptSegment, sid).transcript_id
            s.execute(
                insert(TranscriptSegment),
                [
                    dict(
                        transcript_id=rev,
                        segment_index=i,
                        start_seconds=0,
                        end_seconds=0.5,
                        text=str(i) * 3,
                    )
                    for i in range(1, 10000)
                ],
            )
            s.commit()
        rid = self.organize()
        worker._preflight_batch(rid, 0, 0, 0)
        with Session(self.engine) as s:
            tid = s.exec(select(OrganizationRunTarget.id)).one()
        loaded, tag_queries = [], []

        def count(row, context):
            loaded.append(row.id)

        def track(conn, cursor, statement, *args):
            if "FROM tags" in statement:
                tag_queries.append(statement)

        event.listen(TranscriptSegment, "load", count)
        event.listen(self.engine, "before_cursor_execute", track)
        try:
            _, desc, visible = worker._prepare_prompt(
                rid, tid, {"generate_tags": False}
            )
            assert len(visible) <= len(loaded) <= len(visible) + 32 < 1000
            loaded.clear()
            count_saved = worker._publish_enrichment(
                rid,
                tid,
                {
                    "corrections": [
                        {"segment_id": sid, "new_text": str(22)},
                        {"segment_id": sid + 9999, "new_text": str(33)},
                    ]
                },
                desc,
                visible,
            )
            assert count_saved == 1 and loaded == [sid] and not tag_queries
        finally:
            event.remove(TranscriptSegment, "load", count)
            event.remove(self.engine, "before_cursor_execute", track)
