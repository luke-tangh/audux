import asyncio
import json
import sqlite3
from io import StringIO

import pytest
from app import agent_tasks, mcp_server, organization_tasks
from app.models import AudioItem, Playlist, PlaylistItem
from app.modules.retrieval.indexes import stage_index_refresh
from app.providers import LLMCapabilities
from app.schemas import (
    AgentScope,
    AgentRunCreate,
    OrganizationRunCreate,
    SavedViewQuery,
)
from app.services import (
    agent_service,
    audio_service,
    organization_run_service,
    playlist_service,
    retrieval_service,
)
from sqlalchemy import insert
from sqlmodel import Session, select
from tests.api_test_support import ApiIntegrationTest, confirmed_organization
from tests.api_test_support import confirmed_conversation


class TestLargeLibrary(ApiIntegrationTest):
    @pytest.mark.parametrize("count", [1, 16, 17, 100])
    def test_metadata_ranking_and_substrings_stay_in_scope(self, count):
        selected = list(range(2, count + 2))
        scope = AgentScope(kind="selection", audio_ids=selected)
        with Session(self.engine) as session:
            for term in ("syntheticmarker", "theticmar"):
                hits = retrieval_service.search_segments(session, term, scope, limit=10)["items"]
                assert [row["audio_id"] for row in hits] == selected[:10]

    @pytest.fixture(autouse=True)
    def library(self, api_test_context):
        with Session(self.engine) as session:
            session.execute(
                insert(AudioItem),
                [
                    dict(
                        id=i,
                        file_path=str(self.root_path / f"{i}.wav"),
                        file_name=f"{i}.wav",
                        title_original=f"syntheticmarker {i}",
                    )
                    for i in range(1, 503)
                ],
            )
            stage_index_refresh(session, range(1, 503))
            session.add_all(
                [
                    Playlist(id=1, name="Manual"),
                    Playlist(id=2, name="Other"),
                    Playlist(
                        id=3,
                        name="Smart",
                        kind="smart",
                        query_schema_version=1,
                        query_json=SavedViewQuery(q="syntheticmarker").model_dump_json(),
                    ),
                ]
            )
            session.flush()
            session.execute(
                insert(PlaylistItem),
                [dict(id=i, audio_id=i, order_index=i - 1, playlist_id=1) for i in range(1, 503)]
                + [dict(id=503, audio_id=1, order_index=0, playlist_id=2)],
            )
            session.commit()

    def test_broad_search_uses_bounded_sql_parameters(self):
        with Session(self.engine) as session:
            connection = session.connection().connection.driver_connection
            key = sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER
            old = connection.setlimit(key, 100)
            try:
                page = audio_service.list_audio_items(session, q="syntheticmarker", limit=8, offset=500)
                assert page["total"] == 502 and len(page["items"]) == 2
                page = playlist_service.list_playlist_audio_items(session, 1, q="syntheticmarker")
                assert page["total"] == 502 and len(page["items"]) == 100
                smart = next(p for p in playlist_service.list_playlists(session) if p["kind"] == "smart")
                assert smart["current_count"] == 502
            finally:
                connection.setlimit(key, old)

    def test_move_across_page_boundary_preserves_all_members(self):
        def move(playlist, member, **position):
            return self.client.request(
                "PATCH",
                f"/playlists/{playlist}/items/{member}/position",
                headers=self.auth_headers(include_client=True),
                json=position,
            ).status_code

        assert move(1, 501, direction="up") == 200
        assert move(1, 502, before_item_id=1) == 200
        assert move(1, 2, after_item_id=500) == 200
        assert move(1, 502, before_item_id=503) == 404
        assert move(1, 502, before_item_id=1, direction="up") == 422
        assert move(3, 1, direction="down") == 409
        with Session(self.engine) as session:
            rows = session.exec(
                select(PlaylistItem).where(PlaylistItem.playlist_id == 1).order_by(PlaylistItem.order_index)
            ).all()
            assert [row.id for row in rows] == [502, 1, *range(3, 500), 501, 500, 2]
            assert [row.order_index for row in rows] == list(range(502))

    def test_batch_boundaries_and_status_projection(self):
        with Session(self.engine) as session:
            run_id = organization_run_service.create_run(session, confirmed_organization(session, OrganizationRunCreate()), overview=True)[
                "id"
            ]
            organization_tasks.claim_next_pending_run(session)
        asyncio.run(organization_tasks.execute_run(run_id))
        response = self.client.get(f"/organization-runs/{run_id}/status", headers=self.auth_headers())
        assert response.status_code == 200
        status = response.json()
        assert status["steps"][0]["processed_count"] == 502
        assert status["failed_count"] == 502
        assert status["status"] == "partial"
        assert not {"targets", "proposals", "audit_events"} & status.keys()
        assert len(response.content) < 8192

    @pytest.mark.parametrize("selected", [False, True])
    def test_stdio_search_keeps_the_scope_bounded(self, monkeypatch, selected):
        monkeypatch.setenv("AUDUX_MCP_AUDIO_IDS", "502" if selected else "")
        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "search_scope",
                "arguments": {"query": "syntheticmarker"},
                "_meta": {
                    mcp_server.PROTOCOL_VERSION_META_KEY: mcp_server.MCP_PROTOCOL_VERSION,
                    mcp_server.CLIENT_CAPABILITIES_META_KEY: {},
                },
            },
        }
        output = StringIO()
        mcp_server.serve_stdio(StringIO(json.dumps(request) + "\n"), output)
        result = json.loads(output.getvalue())["result"]["structuredContent"]
        expected = {"kind": "selection", "audio_ids": [502]} if selected else {"kind": "library"}
        assert result["scope"] == expected
        assert result["items"] and all(row["scope"] == expected for row in result["items"])
        if selected:
            assert [row["audio_id"] for row in result["items"]] == [502]

    def test_worker_uses_frozen_ids_without_sending_library_to_provider(self, monkeypatch):
        self.add_setting("llm.endpoint", "http://127.0.0.1:1/v1")
        self.add_setting("llm.model_name", "offline")
        with Session(self.engine) as session:
            conversation = agent_service.create_conversation(session, confirmed_conversation(session))
            agent_service.create_run(session, conversation["id"], AgentRunCreate(expected_scope_revision=conversation["scope_revision"], content="syntheticmarker"))
            run_id = agent_tasks.claim_next_pending_agent_run(session).id
        status = self.client.get(f"/agent/runs/{run_id}/status", headers=self.auth_headers())
        assert set(status.json()) == {"id", "conversation_id", "status", "updated_at"}

        async def probe(*args):
            return LLMCapabilities(tool_calling=True)

        async def complete(**kwargs):
            prompt = kwargs["messages"][0]["content"]
            assert "502" in prompt and len(prompt) < 1200
            return {"choices": [{"message": {"content": "[C1]"}}]}

        monkeypatch.setattr("app.provider_runtime.probe_openai_compatible_capabilities", probe)
        monkeypatch.setattr("app.provider_runtime.call_openai_compatible_chat", complete)
        asyncio.run(agent_tasks.execute_agent_run(run_id))
        with Session(self.engine) as session:
            run = agent_service.get_run(session, run_id)
            assert run["status"] == "done"
            assert len(run["message"]["citations"]) == 1
            assert len(json.dumps(run["tool_calls"][0]["output"]["scope"])) < 150
