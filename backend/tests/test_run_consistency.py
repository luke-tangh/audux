import asyncio
import json

import pytest
from app import agent_tasks, organization_tasks, task_repository, tasks
from app.models import AITask, AudioItem, OrganizationRun, Transcript
from app.providers import LLMCapabilities
from app.schemas import AgentRunCreate, OrganizationRunCreate
from app.search import search_audio_ids
from app.services import (
    agent_service,
    audio_service,
    organization_run_service,
    transcript_service,
)
from app.services.statistics_queries import library_statistics
from sqlmodel import Session, select
from tests.api_test_support import ApiIntegrationTest, confirmed_organization
from tests.api_test_support import confirmed_conversation


class TestRunConsistency(ApiIntegrationTest):
    @pytest.fixture(autouse=True)
    def setup_run(self, api_test_context, monkeypatch):
        self.audio_id = self.add_audio(self.root_path / "sample.wav", root_id=None).id
        self.add_setting("llm.endpoint", "http://127.0.0.1:1/v1")
        self.add_setting("llm.model_name", "offline")
        with Session(self.engine) as session:
            transcript_service.create_transcript_revision(
                session,
                session.get(AudioItem, self.audio_id),
                full_text="syntheticmarker",
                language=None,
                model_name=None,
                segments=[{"segment_index": 0, "start_seconds": 0.0, "end_seconds": 1.0, "text": "syntheticmarker"}],
                source_type="manual",
            )
            session.commit()

        async def probe(*args, **kwargs):
            return LLMCapabilities(tool_calling=True)

        monkeypatch.setattr("app.provider_runtime.probe_openai_compatible_capabilities", probe)

    def start_agent(self):
        with Session(self.engine) as session:
            conversation = agent_service.create_conversation(session, confirmed_conversation(session))
            agent_service.create_run(session, conversation["id"], AgentRunCreate(expected_scope_revision=conversation["scope_revision"], content="syntheticmarker"))
            return agent_tasks.claim_next_pending_agent_run(session).id

    def test_cancel_twice_during_chat(self, monkeypatch):
        run_id = self.start_agent()

        async def complete(**kwargs):
            with Session(self.engine) as session:
                for _ in range(2):
                    assert agent_service.cancel_run(session, run_id)["status"] == "cancel_requested"
            return {"choices": [{"message": {"content": "[C1]"}}]}

        monkeypatch.setattr("app.provider_runtime.call_openai_compatible_chat", complete)
        asyncio.run(agent_tasks.execute_agent_run(run_id))
        with Session(self.engine) as session:
            run = agent_service.get_run(session, run_id)
            assert run["status"] == "canceled"
            assert run["message"] is None

    def test_repeated_organization_cancel_survives_late_completion(self):
        with Session(self.engine) as session:
            run_id = organization_run_service.create_run(session, confirmed_organization(session, OrganizationRunCreate()))["id"]
            organization_tasks.claim_next_pending_run(session)
            for _ in range(2):
                assert organization_run_service.cancel_run(session, run_id, expected_attempt=1)["status"] == "cancel_requested"
        organization_tasks._finish(run_id, "done")
        organization_tasks._finish(run_id, "failed")
        with Session(self.engine) as session:
            assert session.get(OrganizationRun, run_id).status == "canceled"

    def test_uncited_answer_is_not_given_artificial_evidence(self, monkeypatch):
        run_id = self.start_agent()

        async def complete(**kwargs):
            return {"choices": [{"message": {"content": "unsupported [C999]"}}]}

        monkeypatch.setattr("app.provider_runtime.call_openai_compatible_chat", complete)
        asyncio.run(agent_tasks.execute_agent_run(run_id))
        with Session(self.engine) as session:
            run = agent_service.get_run(session, run_id)
            assert run["tool_calls"][0]["output"]["items"]
            assert run["message"]["citations"] == []
            assert "unsupported" not in run["message"]["content"]

    def revise(self):
        with Session(self.engine) as session:
            current = session.exec(select(Transcript).where(Transcript.is_current)).one()
            transcript_service.update_transcript(session, self.audio_id, "newmarker", current.updated_at)

    @pytest.mark.parametrize("change_during", [True, False])
    def test_analysis_bound_to_revision(self, monkeypatch, change_during):
        with Session(self.engine) as session:
            task_id = task_repository.create_task(session, self.audio_id, "analyze").id

        async def complete(**kwargs):
            if change_during:
                self.revise()
            content = json.dumps({"description": "oldmarker", "tags": ["obsolete"]})
            return {"choices": [{"message": {"content": content}}]}

        monkeypatch.setattr("app.provider_runtime.call_openai_compatible_chat", complete)
        asyncio.run(tasks._worker_iteration())
        if not change_during:
            with Session(self.engine) as session:
                assert search_audio_ids(session, "oldmarker") == [self.audio_id]
            self.revise()
        with Session(self.engine) as session:
            task = session.get(AITask, task_id)
            assert task.status == ("failed" if change_during else "done")
            assert session.get(AudioItem, self.audio_id).description_ai is None
            if not change_during:
                assert session.get(AudioItem, self.audio_id).ai_status == "none"
            assert not audio_service.get_audio_ai_suggestions(session, self.audio_id)["tags"]
            assert not search_audio_ids(session, "oldmarker")

    def test_canceled_retry_keeps_content_in_filters(self):
        with Session(self.engine) as session:
            task = task_repository.create_task(session, self.audio_id, "transcribe")
            from app.task_repository import request_task_cancel

            request_task_cancel(session, task.id)
            session.commit()
            assert audio_service.list_audio_items(session, has_transcript=True)["total"] == 1
            assert audio_service.list_audio_items(session, has_transcript=False)["total"] == 0
            assert library_statistics(session)[1]["transcript"]["count"] == 1

    def test_metadata_change_during_analysis_discards_response(self, monkeypatch):
        with Session(self.engine) as session:
            task_id = task_repository.create_task(session, self.audio_id, "analyze").id

        async def complete(**kwargs):
            with Session(self.engine) as session:
                audio_service.update_audio_item(session, self.audio_id, {"title_user": "updated"})
            return {"choices": [{"message": {"content": '{"description":"obsolete"}'}}]}

        monkeypatch.setattr("app.provider_runtime.call_openai_compatible_chat", complete)
        asyncio.run(tasks._worker_iteration())
        with Session(self.engine) as session:
            task = session.get(AITask, task_id)
            assert task.status == "failed" and task.error_code == "ai.source_changed"
            assert task.output_payload is None

    def test_review_pages_and_cancellation(self):
        with Session(self.engine) as session:
            run_id = organization_run_service.create_run(session, confirmed_organization(session, OrganizationRunCreate()))["id"]
            for index in range(51):
                organization_run_service.add_proposal(
                    session,
                    run_id=run_id,
                    audio_id=self.audio_id,
                    source_transcript_id=None,
                    source_segment_id=None,
                    kind="tag",
                    original_value=None,
                    proposed_value={"name": f"tag{index}"},
                    evidence=[],
                )
            session.get(OrganizationRun, run_id).status = "awaiting_review"
            session.commit()
        base = f"/organization-runs/{run_id}"
        first = self.client.get(f"{base}?overview=true", headers=self.auth_headers()).json()
        assert len(first["proposals"]) == 50
        assert first["proposal_counts"] == {"pending": 51}
        second = self.client.get(f"{base}/proposals?offset=50", headers=self.auth_headers()).json()
        assert second["total"] == 51 and len(second["items"]) == 1
        full = self.client.get(base, headers=self.auth_headers()).json()
        assert full["proposals"] == [*first["proposals"], *second["items"]]
        headers = self.auth_headers(include_client=True)
        self.client.post(f"{base}/cancel", params={"expected_attempt": 1}, headers=headers).raise_for_status()
        last_id = second["items"][0]["id"]
        assert (
            self.client.request(
                "PATCH", f"/organization-proposals/{last_id}", headers=headers, json={**self.review_params(run_id), "decision": "accepted"}
            ).status_code
            == 409
        )
        assert self.client.post(f"{base}/apply", headers=headers, json=self.review_params(run_id)).status_code == 409
        assert self.client.get(base, headers=headers).json()["status"] == "canceled"

    @pytest.mark.parametrize("cancel", [True, False])
    def test_organization_checks_source_and_cancel_at_publication(self, monkeypatch, cancel):
        with Session(self.engine) as session:
            run_id = organization_run_service.create_run(session, confirmed_organization(session, OrganizationRunCreate()))["id"]
            organization_tasks.claim_next_pending_run(session)
        invoked = []

        async def complete(**kwargs):
            invoked.append(True)
            if cancel:
                with Session(self.engine) as session:
                    organization_run_service.cancel_run(session, run_id, expected_attempt=1)
            else:
                self.revise()
            return {"choices": [{"message": {"content": "{}"}}]}

        monkeypatch.setattr("app.provider_runtime.call_openai_compatible_chat", complete)
        asyncio.run(organization_tasks.execute_run(run_id))
        assert invoked
        with Session(self.engine) as session:
            result = organization_run_service.get_run(session, run_id)
            assert result["status"] == ("canceled" if cancel else "partial")
            assert result["targets"][0]["status"] == ("ready" if cancel else "conflict")
            assert not result["proposals"]

    def test_late_health_and_scan_results_cannot_replace_cancel(self):
        from app import scanner
        from app.models import LibraryHealthTask, ScanTask
        from app.services import health_task_service, library_service

        root = self.add_library_root(self.root_path / "synthetic")
        with Session(self.engine) as session:
            scan = ScanTask(root_id=root.id, status="running")
            health = LibraryHealthTask(status="running")
            session.add_all([scan, health])
            session.commit()
            scan_id, health_id = scan.id, health.id
            with Session(self.engine) as other:
                library_service.cancel_scan_task(other, scan_id)
                health_task_service.cancel_health_task(other, health_id)
            scanner._update_scan_task(session, scan_id, status="done")
            health_task_service.finish_task(session, health, "done", result={"obsolete": True})
            scanner._update_scan_task(session, scan_id, status="failed")
            health_task_service.finish_task(session, health, "failed")
            assert scan.status == health.status == "canceled"
            assert health.result_json is None

    def test_inflight_provider_call_is_stopped_after_cancel(self, monkeypatch):
        run_id = self.start_agent()
        stopped = []

        async def complete(**kwargs):
            with Session(self.engine) as session:
                agent_service.cancel_run(session, run_id)
            try:
                await asyncio.Event().wait()
            finally:
                stopped.append(True)

        monkeypatch.setattr("app.provider_runtime.call_openai_compatible_chat", complete)
        asyncio.run(asyncio.wait_for(agent_tasks.execute_agent_run(run_id), timeout=5))
        with Session(self.engine) as session:
            assert agent_service.get_run_status(session, run_id)["status"] == "canceled"
        assert stopped == [True]

    def test_proposal_and_answer_share_transaction(self, monkeypatch):
        run_id = self.start_agent()

        async def complete(**kwargs):
            function = {
                "name": "propose_update_metadata",
                "arguments": json.dumps({"audio_id": self.audio_id, "title_user": "preview"}),
            }
            return {"choices": [{"message": {"tool_calls": [{"function": function}]}}]}

        def fail(*args):
            raise RuntimeError("injected failure after staging plan")

        monkeypatch.setattr("app.provider_runtime.call_openai_compatible_chat", complete)
        monkeypatch.setattr(agent_tasks, "_stage_answer", fail)
        with pytest.raises(RuntimeError, match="injected failure"):
            asyncio.run(agent_tasks.execute_agent_run(run_id))
        with Session(self.engine) as session:
            run = agent_service.get_run(session, run_id)
            assert run["status"] == "running"
            assert run["operation_plan"] is None and run["message"] is None
            assert [call["tool_name"] for call in run["tool_calls"]] == ["search_scope"]

    def test_provider_rechecks_consent_before_sending_content(self, monkeypatch):
        from app.models import Setting
        from app.provider_runtime import ChatProvider
        from app.services.errors import ServiceError

        with Session(self.engine) as session:
            session.get(Setting, "llm.endpoint").value = "https://model.invalid/v1"
            session.add(Setting(key="llm.allow_remote_endpoint", value="true"))
            session.commit()
            provider = ChatProvider.load(session, lambda: False)
            session.get(Setting, "llm.allow_remote_endpoint").value = "false"
            session.commit()

        async def unexpected(**kwargs):
            pytest.fail("provider call after consent was withdrawn")

        monkeypatch.setattr("app.provider_runtime.call_openai_compatible_chat", unexpected)
        with pytest.raises(ServiceError) as error:
            asyncio.run(provider.complete(messages=[]))
        assert error.value.code == "security.remote_llm_not_allowed"

    def test_model_change_prevents_dispatch(self, monkeypatch):
        from app.models import Setting
        from app.provider_runtime import ChatProvider
        from app.services.errors import ServiceError

        with Session(self.engine) as session:
            provider = ChatProvider.load(session, lambda: False)
            session.get(Setting, "llm.model_name").value = "different"
            session.commit()

        async def unexpected(**kwargs):
            pytest.fail("provider dispatched with an outdated configuration")

        monkeypatch.setattr("app.provider_runtime.call_openai_compatible_chat", unexpected)
        with pytest.raises(ServiceError) as error:
            asyncio.run(provider.complete(messages=[]))
        assert error.value.code == "ai.provider_changed"

    def test_organization_attaches_and_observes_existing_transcription(self):
        from app.models import OrganizationRunTarget
        from app.schemas import OrganizationRunOptions

        root = self.add_library_root(self.root_path / "waiting")
        audio_id = self.add_audio(self.root_path / "waiting" / "waiting.wav", root_id=root.id).id
        with Session(self.engine) as session:
            task_id = task_repository.create_task(session, audio_id, "transcribe").id
            payload = OrganizationRunCreate(options=OrganizationRunOptions(transcribe_missing=True))
            run_id = organization_run_service.create_run(session, confirmed_organization(session, payload))["id"]
            organization_tasks.claim_next_pending_run(session)
        asyncio.run(organization_tasks._run_preflight_stage(run_id))
        assert organization_tasks._prepare_transcriptions(run_id, True) == [audio_id]
        assert organization_tasks._attach_tasks(run_id, (audio_id,)) == [task_id]
        assert organization_tasks._transcriptions_pending(run_id, [task_id])
        with Session(self.engine) as session:
            session.get(AITask, task_id).status = "done"
            revision = transcript_service.create_transcript_revision(
                session,
                session.get(AudioItem, audio_id),
                full_text="synthetic",
                language=None,
                model_name=None,
                segments=[],
                source_type="asr",
            )
            revision_id = revision.id
            session.get(AITask, task_id).output_payload = json.dumps({"revision_id": revision_id})
            session.commit()
        assert not organization_tasks._transcriptions_pending(run_id, [task_id])
        organization_tasks._complete_transcriptions(run_id, 1)
        with Session(self.engine) as session:
            target = session.exec(
                select(OrganizationRunTarget).where(
                    OrganizationRunTarget.run_id == run_id, OrganizationRunTarget.audio_id == audio_id
                )
            ).one()
            assert target.status == "ready" and target.source_transcript_id == revision_id


@pytest.mark.anyio
async def test_shutdown_drains_a_failing_database_batch():
    import threading

    from app.task_runtime import run_blocking

    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()

    def batch():
        loop.call_soon_threadsafe(started.set)
        release.wait(timeout=3)
        finished.set()
        raise RuntimeError("late failure")

    task = asyncio.create_task(run_blocking(batch))
    await asyncio.wait_for(started.wait(), timeout=3)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished.is_set()


@pytest.mark.anyio
async def test_retired_provider_cannot_send_audio():
    from app.provider_runtime import transcription_provider
    from app.services.errors import ServiceError

    config = {"provider": "faster_whisper"}
    provider = transcription_provider(config, lambda: False)
    with pytest.raises(ServiceError, match="new task"):
        await provider.transcribe("synthetic.wav", config=config)
