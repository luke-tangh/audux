import asyncio
import hashlib
import json
import os
import subprocess
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from pathlib import Path

import pytest
from sqlmodel import SQLModel, Session, create_engine, select

from app import agent_tasks, db
from app.mcp_server import AuduxMcpServer
from app.models import (
    AITask,
    Transcript,
    AgentConversation,
    AgentMessage,
    AgentOperationAuditEvent,
    AgentOperationItem,
    AgentOperationPlan,
    AgentRun,
    AudioItem,
    AudioTag,
    Playlist,
    PlaylistItem,
    McpAuditEvent,
    Tag,
)
from app.services import agent_operation_service, archive_service
from app.services.errors import ServiceError
from app.providers import LLMCapabilities
from tests.api_test_support import ApiIntegrationTest


class TestV09OperationsMcpArchive(ApiIntegrationTest):
    def _run(self, session: Session, audio_ids: list[int]) -> AgentRun:
        conversation = AgentConversation(title="write", scope_json=json.dumps({"kind": "selection", "audio_ids": audio_ids}))
        session.add(conversation)
        session.flush()
        message = AgentMessage(conversation_id=int(conversation.id), role="user", content="organize")
        session.add(message)
        session.flush()
        run = AgentRun(
            conversation_id=int(conversation.id),
            user_message_id=int(message.id),
            status="done",
            scope_json=conversation.scope_json,
        )
        from app.modules.agent.scope import freeze_scope

        session.add(run)
        session.flush()
        freeze_scope(session, run.id, audio_ids)
        session.commit()
        session.refresh(run)
        return run

    def test_operation_plan_is_frozen_atomic_and_one_time(self):
        root = self.add_library_root(self.root_path / "library")
        first = self.add_audio(self.root_path / "library" / "one.mp3", root_id=root.id)
        second = self.add_audio(self.root_path / "library" / "two.mp3", root_id=root.id)
        with Session(self.engine) as session:
            playlist = Playlist(name="Review")
            session.add(playlist)
            session.commit()
            session.refresh(playlist)
            run = self._run(session, [int(first.id), int(second.id)])
            plan = agent_operation_service.create_plan_from_proposals(
                session,
                int(run.id),
                [
                    {"tool_name": "update_metadata", "arguments": {"audio_id": first.id, "title_user": "New title"}},
                    {"tool_name": "accept_tags", "arguments": {"audio_ids": [first.id, second.id], "tag_names": ["Keep"]}},
                    {"tool_name": "add_to_playlist", "arguments": {"audio_ids": [first.id], "playlist_id": playlist.id}},
                ],
            )
            assert plan["status"] == "awaiting_approval"
            assert plan["target_audio_ids"] == [first.id, second.id]
            assert all("before" in row and "after" in row for row in plan["items"])

            completed = agent_operation_service.approve_and_execute(session, plan["id"], plan["fingerprint"])
            assert completed["status"] == "done"
            assert session.get(AudioItem, first.id).title_user == "New title"
            tag = session.exec(select(Tag).where(Tag.name == "Keep")).one()
            assert session.get(AudioTag, (first.id, tag.id)) is not None
            assert session.get(AudioTag, (second.id, tag.id)) is not None
            assert session.exec(select(PlaylistItem).where(PlaylistItem.playlist_id == playlist.id)).one().audio_id == first.id
            events = session.exec(select(AgentOperationAuditEvent).where(AgentOperationAuditEvent.plan_id == plan["id"])).all()
            assert [row.event_type for row in events] == ["proposed", "approved", "executed"]

            with pytest.raises(ServiceError) as replayed:
                agent_operation_service.approve_and_execute(session, plan["id"], plan["fingerprint"])
            assert replayed.value.code == "agent.operation_approval_replayed"

    @pytest.mark.parametrize("second", ["approve", "reject"])
    def test_concurrent_plan_decisions_are_exclusive(self, second):
        root = self.add_library_root(self.root_path / "library")
        audio = self.add_audio(self.root_path / "library" / "one.mp3", root_id=root.id)
        with Session(self.engine) as session:
            playlist = Playlist(name="Review")
            session.add(playlist)
            run = self._run(session, [audio.id])
            plan = agent_operation_service.create_plan_from_proposals(session, run.id, [{
                "tool_name": "add_to_playlist",
                "arguments": {"audio_ids": [audio.id], "playlist_id": playlist.id},
            }])

        barrier = Barrier(2)

        def decide(action):
            with Session(self.engine) as session:
                cached = session.get(AgentOperationPlan, plan["id"])
                assert cached.status == "awaiting_approval"
                barrier.wait(timeout=5)
                try:
                    if action == "reject":
                        return agent_operation_service.reject_plan(session, plan["id"])["status"]
                    return agent_operation_service.approve_and_execute(
                        session, plan["id"], plan["fingerprint"]
                    )["status"]
                except ServiceError as error:
                    assert error.status_code == 409
                    return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(decide, ["approve", second]))
        assert results.count("conflict") == 1
        with Session(self.engine) as session:
            events = session.exec(select(AgentOperationAuditEvent.event_type).order_by(AgentOperationAuditEvent.id)).all()
            assert events == (["proposed", "approved", "executed"] if "done" in results else ["proposed", "rejected"])
            assert len(session.exec(select(PlaylistItem)).all()) == int("done" in results)

    def test_operation_plan_rejects_scope_expansion_and_stale_before_value(self):
        root = self.add_library_root(self.root_path / "library")
        allowed = self.add_audio(self.root_path / "library" / "allowed.mp3", root_id=root.id)
        blocked = self.add_audio(self.root_path / "library" / "blocked.mp3", root_id=root.id)
        with Session(self.engine) as session:
            run = self._run(session, [int(allowed.id)])
            with pytest.raises(ServiceError) as outside:
                agent_operation_service.create_plan_from_proposals(
                    session,
                    int(run.id),
                    [{"tool_name": "accept_tags", "arguments": {"audio_ids": [blocked.id], "tag_names": ["No"]}}],
                )
            assert outside.value.code == "agent.scope_violation"

            plan = agent_operation_service.create_plan_from_proposals(
                session,
                int(run.id),
                [{"tool_name": "update_metadata", "arguments": {"audio_id": allowed.id, "title_user": "Planned"}}],
            )
            row = session.get(AudioItem, allowed.id)
            row.title_user = "Manual edit"
            session.add(row)
            session.commit()
            with pytest.raises(ServiceError) as stale:
                agent_operation_service.approve_and_execute(session, plan["id"], plan["fingerprint"])
            assert stale.value.code == "agent.operation_target_stale"
            assert session.get(AudioItem, allowed.id).title_user == "Manual edit"

    def test_deleting_conversation_removes_operation_plan_and_audit_graph(self):
        root = self.add_library_root(self.root_path / "library")
        audio = self.add_audio(self.root_path / "library" / "one.mp3", root_id=root.id)

        with Session(self.engine) as session:
            run = self._run(session, [int(audio.id)])
            conversation_id = int(run.conversation_id)
            run_id = int(run.id)
            plan = agent_operation_service.create_plan_from_proposals(
                session,
                run_id,
                [
                    {
                        "tool_name": "update_metadata",
                        "arguments": {
                            "audio_id": audio.id,
                            "title_user": "Planned title",
                        },
                    }
                ],
            )
            plan_id = int(plan["id"])

        path = f"/agent/conversations/{conversation_id}"
        headers = self.auth_headers(include_client=True)
        stale = self.deletion_params(path)
        with Session(self.engine) as session:
            agent_operation_service.reject_plan(session, plan_id)
        assert self.client.request("DELETE", path, json=stale, headers=headers).status_code == 409
        with Session(self.engine) as session:
            assert session.get(AgentOperationPlan, plan_id).status == "rejected"
            assert session.exec(select(AgentOperationAuditEvent).where(
                AgentOperationAuditEvent.plan_id == plan_id
            )).first()
        deleted = self.client.request("DELETE", path, json=self.deletion_params(path), headers=headers)
        assert deleted.status_code == 200, deleted.text
        assert deleted.json() == {"ok": True}

        with Session(self.engine) as session:
            assert session.get(AgentConversation, conversation_id) is None
            assert session.get(AgentRun, run_id) is None
            assert session.get(AgentOperationPlan, plan_id) is None
            assert session.exec(
                select(AgentOperationItem).where(
                    AgentOperationItem.plan_id == plan_id
                )
            ).all() == []
            assert session.exec(
                select(AgentOperationAuditEvent).where(
                    AgentOperationAuditEvent.plan_id == plan_id
                )
            ).all() == []

    def test_agent_tool_call_creates_api_approvable_plan(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ):
        root = self.add_library_root(self.root_path / "library")
        audio = self.add_audio(self.root_path / "library" / "one.mp3", root_id=root.id)
        self.add_setting("llm.endpoint", "http://127.0.0.1:1234/v1")
        self.add_setting("llm.model_name", "test-model")
        conversation = self.client.post(
            "/agent/conversations",
            headers=self.auth_headers(include_client=True),
            json={**self.conversation_params({"kind": "audio", "audio_id": audio.id})},
        ).json()
        run = self.client.post(
            f"/agent/conversations/{conversation['id']}/runs",
            headers=self.auth_headers(include_client=True),
            json={"expected_scope_revision": conversation["scope_revision"], "content": "把标题改成新标题"},
        ).json()

        async def capabilities(*args, **kwargs):
            return LLMCapabilities(tool_calling=True)

        async def complete(*args, **kwargs):
            assert kwargs["tool_choice"] == "auto"
            assert all(row["function"]["name"].startswith("propose_") for row in kwargs["tools"])
            return {
                "choices": [{
                    "message": {
                        "content": None,
                        "tool_calls": [{
                            "id": "call-1",
                            "type": "function",
                            "function": {
                                "name": "propose_update_metadata",
                                "arguments": json.dumps({"audio_id": audio.id, "title_user": "新标题"}),
                            },
                        }],
                    },
                }],
            }

        monkeypatch.setattr(agent_tasks.db, "engine", self.engine)
        monkeypatch.setattr("app.provider_runtime.probe_openai_compatible_capabilities", capabilities)
        monkeypatch.setattr("app.provider_runtime.call_openai_compatible_chat", complete)
        with Session(self.engine) as session:
            assert agent_tasks.claim_next_pending_agent_run(session) is not None
        asyncio.run(agent_tasks.execute_agent_run(run["id"]))

        detail = self.client.get(f"/agent/runs/{run['id']}", headers=self.auth_headers()).json()
        plan = detail["operation_plan"]
        assert detail["status"] == "done"
        assert plan["items"][0]["before"] == {"title_user": None}
        blocked_run = self.client.post(
            f"/agent/conversations/{conversation['id']}/runs",
            headers=self.auth_headers(include_client=True),
            json={"expected_scope_revision": conversation["scope_revision"], "content": "再运行一次"},
        )
        assert blocked_run.status_code == 409
        assert blocked_run.json()["detail"]["code"] == "agent.operation_plan_pending"
        approved = self.client.post(
            f"/agent/operation-plans/{plan['id']}/approve",
            headers=self.auth_headers(include_client=True),
            json={"fingerprint": plan["fingerprint"]},
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "done"
        with Session(self.engine) as session:
            assert session.get(AudioItem, audio.id).title_user == "新标题"

    def test_mcp_exposes_only_read_tools_and_enforces_frozen_scope(self):
        root = self.add_library_root(self.root_path / "library")
        allowed = self.add_audio(self.root_path / "library" / "allowed.mp3", root_id=root.id)
        blocked = self.add_audio(self.root_path / "library" / "blocked.mp3", root_id=root.id)
        with Session(self.engine) as session:
            server = AuduxMcpServer(session, frozenset({int(allowed.id)}))
            metadata = {
                "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientInfo": {"name": "audux-test", "version": "1"},
                "io.modelcontextprotocol/clientCapabilities": {},
            }
            discovered = server.dispatch({"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {"_meta": metadata}})
            assert discovered["result"]["supportedVersions"][0] == "2026-07-28"
            assert discovered["result"]["resultType"] == "complete"
            assert discovered["result"]["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "audux"
            listed = server.dispatch({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {"_meta": metadata}})
            names = {row["name"] for row in listed["result"]["tools"]}
            assert {"list_audio", "search_scope", "get_audio_details", "get_transcript", "get_playlist", "scope_statistics"}.issubset(names)
            assert not any(name.startswith("propose_") for name in names)
            denied = server.dispatch({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_audio_details", "arguments": {"audio_id": blocked.id}, "_meta": metadata}})
            assert denied["result"]["isError"] is True
            allowed_call = server.dispatch({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "get_audio_details", "arguments": {"audio_id": allowed.id}, "_meta": metadata}})
            output = allowed_call["result"]["structuredContent"]
            assert output["audio_id"] == allowed.id
            assert "file_path" not in output
            audits = session.exec(select(McpAuditEvent).order_by(McpAuditEvent.id)).all()
            assert [(row.tool_name, row.status) for row in audits] == [
                ("get_audio_details", "failed"),
                ("get_audio_details", "done"),
            ]

    def test_mcp_validates_modern_metadata_and_keeps_legacy_stdio_compatibility(self):
        with Session(self.engine) as session:
            modern_server = AuduxMcpServer(session, frozenset())
            missing_metadata = modern_server.dispatch(
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
            )
            assert missing_metadata["error"]["code"] == -32602

            unsupported = modern_server.dispatch(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/list",
                    "params": {
                        "_meta": {
                            "io.modelcontextprotocol/protocolVersion": "1900-01-01",
                            "io.modelcontextprotocol/clientCapabilities": {},
                        }
                    },
                }
            )
            assert unsupported["error"] == {
                "code": -32022,
                "message": "Unsupported protocol version",
                "data": {
                    "supported": ["2026-07-28", "2025-11-25", "2025-06-18", "2024-11-05"],
                    "requested": "1900-01-01",
                },
            }

            legacy_server = AuduxMcpServer(session, frozenset())
            initialized = legacy_server.dispatch(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18"},
                }
            )
            assert initialized["result"]["protocolVersion"] == "2025-06-18"
            legacy_list = legacy_server.dispatch(
                {"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}}
            )
            assert "resultType" not in legacy_list["result"]
            assert legacy_list["result"]["tools"]

    @pytest.mark.parametrize("entrypoint", ["run.py", "run_browser_lite.py"])
    def test_real_stdio_mcp_seam(self, tmp_path: Path, entrypoint: str):
        repository_root = Path(__file__).resolve().parents[2]
        metadata = {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientInfo": {"name": "audux-test", "version": "1"},
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        requests = "".join(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": method,
                    "params": {"_meta": metadata},
                },
                ensure_ascii=False,
            ) + "\n"
            for request_id, method in [(1, "server/discover"), (2, "tools/list"), ("中文", "ping")]
        )
        environment = dict(os.environ)
        environment["HOME"] = str(tmp_path / "mcp-home")
        environment["AUDUX_DATA_DIR"] = str(tmp_path / "mcp-data")
        environment["AUDUX_BROWSER_PORT"] = "invalid"
        environment["PYTHONIOENCODING"] = "ascii"
        completed = subprocess.run(
            [sys.executable, str(repository_root / "backend" / entrypoint), "--mcp"],
            cwd=repository_root / "backend",
            env=environment,
            input=requests,
            encoding="utf-8",
            capture_output=True,
            timeout=15,
            check=True,
        )
        responses = [json.loads(line) for line in completed.stdout.splitlines()]
        assert [row["id"] for row in responses] == [1, 2, "中文"]
        assert responses[0]["result"]["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "audux"
        assert responses[0]["result"]["supportedVersions"][0] == "2026-07-28"
        tools = responses[1]["result"]["tools"]
        assert tools and not any(tool["name"].startswith("propose_") for tool in tools)
        assert completed.stderr == ""
        assert not (tmp_path / "mcp-data" / "local_api_token").exists()

    def test_portable_archive_keeps_free_text_and_omits_credential_settings(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ):
        archive_dir = tmp_path / "archives"
        import_dir = tmp_path / "imports"
        monkeypatch.setattr(archive_service, "ARCHIVES_DIR", archive_dir)
        monkeypatch.setattr(archive_service, "IMPORTS_DIR", import_dir)
        root = self.add_library_root(self.root_path / "library")
        audio = self.add_audio(self.root_path / "library" / "one.mp3", root_id=root.id)
        self.add_setting("llm.api_key", "must-not-leak")
        self.add_setting("llm.model_name", "safe-model")

        with Session(self.engine) as session:
            note = "Private note mentioning /example/private/recordings"
            session.add(Transcript(media_version=audio.media_version, audio_id=audio.id, full_text=note))
            session.commit()
            archive = archive_service.create_archive(session)
            path = archive_dir / archive["file_name"]
            raw = path.read_bytes()
            with zipfile.ZipFile(path) as bundle:
                data = bundle.read("data.json")
                assert b"must-not-leak" not in data + bundle.read("manifest.json")
                assert note.encode() in data
                tables = json.loads(data)["tables"]
                assert "settings" not in tables
                assert "path" not in tables["library_roots"][0]
                assert "file_path" not in tables["audio_items"][0]
            report = archive_service.import_dry_run(session, raw)
            assert report["can_import"] is False
            assert report["missing_audio"] == 1
            assert report["merge_strategy"] == "empty_library_only"
            diagnostic = archive_service.create_diagnostic_bundle(session)
            diagnostic_path = archive_dir / diagnostic["file_name"]
            with zipfile.ZipFile(diagnostic_path) as bundle:
                content = bundle.read("diagnostic.json")
            assert b"must-not-leak" not in content
            assert note.encode() not in content
            assert str(self.root_path).encode() not in content
            assert b'"transcripts_included":false' in content

        assert Path(archive_service.archive_response(archive["id"]).path) == path
        route_report = self.client.post(
            "/maintenance/archives/import/dry-run",
            headers=self.auth_headers(include_client=True),
            files={"file": ("library.audux.zip", raw, "application/zip")},
        )
        assert route_report.status_code == 200, route_report.text
        assert route_report.json()["can_import"] is False
        assert Path(archive_service.diagnostic_response(diagnostic["id"]).path) == diagnostic_path

        empty_path = tmp_path / "empty.sqlite"
        empty_engine = create_engine(f"sqlite:///{empty_path}", connect_args={"check_same_thread": False})
        monkeypatch.setattr(db, "engine", empty_engine)
        SQLModel.metadata.create_all(empty_engine)
        db.create_current_schema_objects()
        try:
            with Session(empty_engine) as empty_session:
                empty_report = archive_service.import_dry_run(empty_session, raw)
                assert empty_report["can_import"] is True
                result = archive_service.execute_import(
                    empty_session,
                    empty_report["archive_id"],
                    empty_report["fingerprint"],
                )
                assert result["ok"] is True
                imported = empty_session.get(AudioItem, audio.id)
                assert imported is not None
                assert imported.is_missing is True
                assert imported.library_root_id is None
                assert str(self.root_path) not in imported.file_path
        finally:
            empty_engine.dispose()

    def test_archive_limits_match_on_export_and_import(self, monkeypatch):
        directory = self.root_path / "portable"
        monkeypatch.setattr(archive_service, "ARCHIVES_DIR", directory)
        audio = self.add_audio(self.root_path / "long.mp3", root_id=None)
        with Session(self.engine) as session:
            session.add(Transcript(media_version=audio.media_version, audio_id=audio.id, full_text="a" * 100_000))
            session.commit()
            original = archive_service.create_archive(session)
            path = directory / original["file_name"]
            with zipfile.ZipFile(path) as bundle:
                expanded = sum(info.file_size for info in bundle.infolist())
            assert path.stat().st_size < expanded

            monkeypatch.setattr(archive_service, "MAX_ARCHIVE_BYTES", expanded - 1)
            with pytest.raises(ServiceError) as exported:
                archive_service.create_archive(session)
            with pytest.raises(ServiceError) as imported:
                archive_service.import_dry_run(session, path.read_bytes())
            assert exported.value.code == imported.value.code == "archive.too_large"
            assert exported.value.status_code == imported.value.status_code == 413
            assert list(directory.iterdir()) == [path]

            monkeypatch.setattr(archive_service, "MAX_ARCHIVE_BYTES", expanded)
            archive_service._read_archive(path.read_bytes())
            assert archive_service.create_archive(session)["size_bytes"] <= expanded

    def test_archive_dry_run_rejects_invalid_table_rows(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ):
        archive_dir = tmp_path / "archives"
        import_dir = tmp_path / "imports"
        monkeypatch.setattr(archive_service, "ARCHIVES_DIR", archive_dir)
        monkeypatch.setattr(archive_service, "IMPORTS_DIR", import_dir)

        with Session(self.engine) as session:
            archive = archive_service.create_archive(session)
        source = archive_dir / archive["file_name"]
        with zipfile.ZipFile(source) as bundle:
            manifest = json.loads(bundle.read("manifest.json"))
            payload = json.loads(bundle.read("data.json"))

        payload["tables"]["tags"].append({"id": 1})
        data = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        manifest["counts"]["tags"] = 1
        manifest["data_sha256"] = hashlib.sha256(data).hexdigest()
        invalid = tmp_path / "invalid.audux.zip"
        with zipfile.ZipFile(invalid, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr(
                "manifest.json",
                json.dumps(
                    manifest,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    sort_keys=True,
                ).encode("utf-8"),
            )
            bundle.writestr("data.json", data)

        response = self.client.post(
            "/maintenance/archives/import/dry-run",
            headers=self.auth_headers(include_client=True),
            files={"file": ("invalid.audux.zip", invalid.read_bytes(), "application/zip")},
        )
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "archive.invalid"

    def test_failed_agent_transcription_rolls_back_the_whole_plan(self):
        self.add_setting("asr.provider", "external")
        self.add_setting("asr.external.endpoint", "http://127.0.0.1:9999/v1")
        self.add_setting("asr.external.model_name", "fixture")
        audio = self.add_audio(self.root_path / "detached.mp3", root_id=None)
        with Session(self.engine) as session:
            run = self._run(session, [audio.id])
            plan = agent_operation_service.create_plan_from_proposals(session, run.id, [
                {"tool_name": "update_metadata", "arguments": {"audio_id": audio.id, "title_user": "New"}},
                {"tool_name": "queue_transcription", "arguments": {"audio_ids": [audio.id]}},
            ])
            with pytest.raises(ServiceError) as failed:
                agent_operation_service.approve_and_execute(session, plan["id"], plan["fingerprint"])
            assert failed.value.code == "audio.outside_library"
            assert session.get(AudioItem, audio.id).title_user is None
            assert session.exec(select(AITask)).all() == []
            assert session.get(AgentOperationPlan, plan["id"]).status == "failed"

    def test_archive_recovers_only_results_without_transferring_active_tasks(self, monkeypatch):
        monkeypatch.setattr(archive_service, "ARCHIVES_DIR", self.root_path / "archives")
        monkeypatch.setattr(archive_service, "IMPORTS_DIR", self.root_path / "imports")
        first, repeat = [
            self.add_audio(self.root_path / name, root_id=None, transcript_status="running", ai_status="pending")
            for name in ["first.mp3", "repeat.mp3"]
        ]
        with Session(self.engine) as session:
            session.add(Transcript(media_version=repeat.media_version, audio_id=repeat.id, full_text="prior result"))
            session.get(AudioItem, repeat.id).description_ai = "prior analysis"
            for audio in [first, repeat]:
                session.add(AITask(audio_id=audio.id, task_type="transcribe", status="running"))
                session.add(AITask(audio_id=audio.id, task_type="analyze", status="pending"))
            session.commit()
            portable = archive_service._export_payload(session)["tables"]
            assert [audio["transcript_status"] for audio in portable["audio_items"]] == ["none", "done"]
            assert session.get(AudioItem, first.id).transcript_status == "running"
            # Older archives still contain busy statuses without their tasks.
            for row in portable["audio_items"]:
                row.update(transcript_status="running", ai_status="pending")
            monkeypatch.setattr(archive_service, "_export_payload", lambda _: {"tables": portable})
            report = archive_service.create_archive(session)
            data = (archive_service.ARCHIVES_DIR / report["file_name"]).read_bytes()
        target = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(target)
        db.create_current_schema_objects(target)
        with Session(target) as session:
            preview = archive_service.import_dry_run(session, data)
            archive_service.execute_import(session, preview["archive_id"], preview["fingerprint"])
            assert session.exec(select(AITask)).all() == []
            for audio, status in [(first, "none"), (repeat, "done")]:
                result = session.get(AudioItem, audio.id)
                assert result.transcript_status == result.ai_status == status
        target.dispose()
