"""Round-trip scope consent and last-moment evidence checks with isolated SQLite."""

import asyncio
import json
import sqlite3
from contextlib import contextmanager

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from app import agent_tasks, provider_runtime, scanner, task_runtime
from app.models import AgentConversation, AgentRun, AudioItem
from app.modules.retrieval.indexes import stage_index_refresh
from app.providers import LLMCapabilities
from app.schemas import AgentRunCreate, AgentScope
from app.services import (
    agent_operation_service as operations,
    agent_service as agent,
    audio_deletion_service,
    audio_service,
)
from app.services import deletion_preview
from app.services.errors import ServiceError
from tests.api_test_support import confirmed_conversation
from tests.test_confirmed_inputs import ConfirmedInputsFixture, tone


class TestAgentBoundaries(ConfirmedInputsFixture):
    def pending_run(self):
        with Session(self.engine) as s:
            c = agent.create_conversation(s, confirmed_conversation(s))
            return agent.create_run(s, c["id"], AgentRunCreate(
                expected_scope_revision=c["scope_revision"], content="1",
            ))["id"]

    @pytest.mark.parametrize("cancel", [True, False])
    def test_search_allows_edits_and_cancellation(self, monkeypatch, cancel):
        self.revision()
        rid = self.pending_run()
        execute = agent_tasks.DEFAULT_TOOL_REGISTRY.execute
        observed = []

        def interleave(name, args, context, **kwargs):
            hits = execute(name, args, context, **kwargs)
            assert hits["items"]
            with Session(self.engine) as other:
                other.connection().exec_driver_sql("PRAGMA busy_timeout=250")
                audio_service.update_audio_item(other, self.aid, {"title_user": "edited"})
                if cancel:
                    observed.append(agent.cancel_run(other, rid)["status"])
            if cancel:
                # A canceled long query must abort before returning rows.
                context.session.execute(text("""
                    WITH RECURSIVE n(x) AS (VALUES(1) UNION ALL
                        SELECT x+1 FROM n WHERE x<100000) SELECT sum(x) FROM n
                """)).one()
            observed.append("returned")
            return hits

        async def probe(*args, **kwargs):
            return LLMCapabilities(tool_calling=True)

        async def chat(**kwargs):
            pytest.fail("Canceled or stale evidence reached the model")

        monkeypatch.setattr(agent_tasks.DEFAULT_TOOL_REGISTRY, "execute", interleave)
        monkeypatch.setattr(provider_runtime, "probe_openai_compatible_capabilities", probe)
        monkeypatch.setattr(provider_runtime, "call_openai_compatible_chat", chat)
        asyncio.run(agent_tasks._worker_iteration())
        with Session(self.engine) as s:
            run = agent.get_run(s, rid)
            assert not run["tool_calls"]
            assert s.get(AudioItem, self.aid).title_user == "edited"
            if cancel:
                assert observed == ["cancel_requested"] and run["status"] == "canceled"
            else:
                assert observed == ["returned"] and run["error_code"] == "agent.evidence_changed"

    @pytest.mark.parametrize("cancel", [False, True])
    @pytest.mark.parametrize("success", [False, True])
    def test_busy_terminal_write_retries_only_finalization(self, monkeypatch, cancel, success):
        rid = self.pending_run()
        probes = []
        completions = []
        busy = []
        writer = sqlite3.connect(self.db_path, check_same_thread=False)

        def timeout(connection, record, proxy):
            connection.execute("PRAGMA busy_timeout=20")

        def release_on_busy(context):
            if getattr(context.original_exception, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY:
                busy.append(True)
                writer.rollback()
                if cancel:
                    with Session(self.engine) as other:
                        agent.cancel_run(other, rid)

        async def probe(self):
            probes.append(rid)
            if success:
                return LLMCapabilities(tool_calling=True)
            writer.execute("BEGIN IMMEDIATE")
            raise RuntimeError("fixture")

        async def complete(self, **kwargs):
            completions.append(rid)
            writer.execute("BEGIN IMMEDIATE")
            return {"choices": [{"message": {"content": ""}}]}

        monkeypatch.setattr(agent_tasks.ChatProvider, "probe", probe)
        monkeypatch.setattr(agent_tasks.ChatProvider, "complete", complete)
        event.listen(self.engine, "checkout", timeout)
        event.listen(self.engine, "handle_error", release_on_busy)
        try:
            asyncio.run(asyncio.wait_for(agent_tasks._worker_iteration(), 5))
        finally:
            event.remove(self.engine, "handle_error", release_on_busy)
            event.remove(self.engine, "checkout", timeout)
            writer.close()
        with Session(self.engine) as s:
            assert probes == [rid] and busy == [True]
            assert completions == ([rid] if success else [])
            terminal = "done" if success else "failed"
            assert s.get(AgentRun, rid).status == ("canceled" if cancel else terminal)

    def test_permanent_write_failure_is_not_retried(self):
        def fail():
            raise OperationalError("fixture", (), sqlite3.OperationalError("fixture"))
        with pytest.raises(OperationalError):
            asyncio.run(task_runtime.finalize_with_retry(fail))

    def test_confirmation_survives_reopening_only_for_reviewed_version(self):
        with Session(self.engine) as s:
            original = agent.create_conversation(s, confirmed_conversation(s))
            cid = original["id"]
            assert not original["scope_review_required"]
        for i in (1, 2):
            tone(self.path, i)
            with Session(self.engine) as s:
                scanner.scan_library_root(s, self.root_id)
            with Session(self.engine) as s:
                detail = agent.get_conversation(s, cid)
                assert detail["scope_review_required"]
                payload = AgentRunCreate(
                    expected_scope_revision=detail["scope_revision"], content=str(i)
                )
                with pytest.raises(ServiceError, match="Scope changed"):
                    agent.create_run(s, cid, payload)
                s.rollback()
                assert len(s.exec(select(AgentRun.id)).all()) == i - 1
                payload.confirm_scope_change = True
                run = agent.create_run(s, cid, payload)
                agent.cancel_run(s, run["id"])
            with Session(self.engine) as s:
                assert not agent.get_conversation(s, cid)["scope_review_required"]

    @pytest.mark.parametrize(
        "action", ["delete", "replace", "edit", "revision", "unchanged"]
    )
    def test_recheck_before_chat(self, monkeypatch, action):
        self.revision()
        with Session(self.engine) as s:
            audio = s.get(AudioItem, self.aid)
            audio.title_user = "sample" if action == "revision" else "1"
            version = audio.media_version
            stage_index_refresh(s, self.aid)
            s.commit()
        with Session(self.engine) as s:
            conversation = agent.create_conversation(s, confirmed_conversation(s))
            rid = agent.create_run(
                s,
                conversation["id"],
                AgentRunCreate(
                    expected_scope_revision=conversation["scope_revision"],
                    content=str(1),
                ),
            )["id"]
        sent = []

        async def probe(*args, **kwargs):
            return LLMCapabilities(tool_calling=True)

        async def chat(**kwargs):
            sent.append(True)
            return {"choices": [{"message": {"content": "[C1]"}}]}

        search = agent_tasks._run_scope_search

        def interleave(*args):
            result = search(*args)
            assert result["items"]
            if action == "revision":
                assert any(row["revision_id"] for row in result["items"])
                self.revision()
            with Session(self.engine) as s:
                if action == "delete":
                    audio_deletion_service.delete_audio_item(s, self.aid, version, deletion_preview.audio(s, self.aid)["revision"])
                elif action == "edit":
                    audio_service.update_audio_item(s, self.aid, {"title_user": "2"})
                elif action == "replace":
                    tone(self.path, 4)
                    scanner.scan_library_root(s, self.root_id)
            return result

        monkeypatch.setattr(
            provider_runtime, "probe_openai_compatible_capabilities", probe
        )
        monkeypatch.setattr(provider_runtime, "call_openai_compatible_chat", chat)
        monkeypatch.setattr(agent_tasks, "_run_scope_search", interleave)
        asyncio.run(agent_tasks._worker_iteration())
        with Session(self.engine) as s:
            run = s.get(AgentRun, rid)
            if action == "unchanged":
                assert sent == [True]
                assert run.status == "done"
            else:
                assert (
                    run.status == "failed"
                    and run.error_code == "agent.evidence_changed"
                )
                assert not sent

    def test_conversation_download_keeps_private_runtime_fields_local(self):
        scope = AgentScope(kind="library_root", library_root_id=self.root_id)
        with Session(self.engine) as s:
            convo = agent.create_conversation(s, confirmed_conversation(s, scope))
            cid = convo["id"]
            agent.create_run(
                s,
                cid,
                AgentRunCreate(
                    expected_scope_revision=convo["scope_revision"], content=str(1)
                ),
            )
            rid = agent_tasks.claim_next_pending_agent_run(s).id
        calls = [
            {
                "function": {
                    "name": "propose_queue_transcription",
                    "arguments": json.dumps({"audio_ids": [self.aid]}),
                }
            }
        ]
        agent_tasks._publish_response(
            rid, {"tool_calls": calls}, [], frozenset([self.aid]), cid
        )
        with Session(self.engine) as s:
            live = agent.get_conversation(s, cid)
            item = live["runs"][0]["operation_plan"]["items"][0]
            assert item["after"]["endpoint"] == self.endpoint
            assert str(self.path.parent) in live["scope_label"]
        response = self.client.get(
            f"/agent/conversations/{cid}/export", headers=self.headers
        )
        assert response.status_code == 200
        data = response.json()
        assert data["export_schema_version"] == 2
        assert data["scope_label"] == f"#{self.root_id}"
        assert len(data["messages"]) == 2
        assert self.endpoint not in response.text
        assert json.dumps(str(self.path.parent))[1:-1] not in response.text
        assert "arguments" not in data["runs"][0]["tool_calls"][0]
        assert "fingerprint" not in data["runs"][0]["operation_plan"]
        assert "after" not in data["runs"][0]["operation_plan"]["items"][0]

    @contextmanager
    def reads(self):
        queries = []

        def count(conn, cursor, statement, *args):
            if statement.lstrip().startswith(("SELECT", "WITH")):
                queries.append(statement)

        event.listen(self.engine, "before_cursor_execute", count)
        try:
            yield queries
        finally:
            event.remove(self.engine, "before_cursor_execute", count)

    @pytest.mark.parametrize("size", [1, 200])
    def test_summary_queries_for_distinct_selections(self, size):
        with Session(self.engine) as s:
            audios = [
                AudioItem(
                    file_path=str(self.root_path / f"x{i}.wav"), file_name=f"x{i}.wav"
                )
                for i in range(size)
            ]
            s.add_all(audios)
            s.flush()
            ids = [a.id for a in audios]
            for aid in ids:
                scope = AgentScope(kind="selection", audio_ids=[self.aid, aid])
                s.add(AgentConversation(scope_json=scope.model_dump_json()))
            s.add(AgentConversation(scope_json=scope.model_dump_json()))
            s.add(
                AgentConversation(
                    scope_json=AgentScope(
                        kind="audio", audio_id=ids[-1]
                    ).model_dump_json()
                )
            )
            s.commit()
            with self.reads() as queries:
                listing = agent.list_conversations(s)
                assert len(queries) == 2
            assert listing[0]["scope_audio_count"] == 1
            assert all(c["scope_audio_count"] == 2 for c in listing[1:])
            s.delete(audios[-1])
            s.commit()
            again = agent.list_conversations(s)
            assert sum(c["scope_error"] == "agent.scope_not_found" for c in again) == 3

    @pytest.mark.parametrize(
        "size,conflict", [(1, False), (10, False), (20, False), (20, True)]
    )
    def test_batched_metadata_approval(self, size, conflict):
        from app.search import search_audio_ids

        for i in range(1, size):
            tone(self.path.with_name(f"item{i}.wav"), i)
        with Session(self.engine) as s:
            scanner.scan_library_root(s, self.root_id)
            ids = s.exec(select(AudioItem.id).order_by(AudioItem.id)).all()
        rid = self.agent_run()
        proposals = [
            {
                "tool_name": "update_metadata",
                "arguments": {"audio_id": aid, "title_user": "indexedword"},
            }
            for aid in ids
        ]
        with Session(self.engine) as s:
            with self.reads() as queries:
                plan = operations.create_plan_from_proposals(s, rid, proposals)
                assert len(queries) <= 6
            if conflict:
                with Session(self.engine) as other:
                    audio_service.update_audio_item(
                        other, ids[-1], {"title_user": "newer"}
                    )
                with pytest.raises(ServiceError) as error:
                    operations.approve_and_execute(s, plan["id"], plan["fingerprint"])
                assert error.value.code == "agent.operation_target_stale"
                assert not search_audio_ids(s, "indexedword")
                assert "indexedword" not in s.exec(select(AudioItem.title_user)).all()
            else:
                with self.reads() as queries:
                    result = operations.approve_and_execute(
                        s, plan["id"], plan["fingerprint"]
                    )
                    assert len(queries) <= 10
                assert result["status"] == "done"
                assert set(search_audio_ids(s, "indexedword")) == set(ids)
