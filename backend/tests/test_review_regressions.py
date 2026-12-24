"""Offline, synthetic upgrade and review scenarios for Lite 2.0."""

import asyncio
import json

import pytest
from sqlmodel import Session, select

from app import agent_tasks, organization_tasks, tasks
from app.models import (
    AITask,
    AudioItem,
    OrganizationProposal,
    OrganizationRun,
    Setting,
    Transcript,
    TranscriptSegment,
)
from app.providers import LLMCapabilities
from app.schemas import AgentRunCreate, OrganizationRunCreate
from app.services import (
    agent_operation_service,
    agent_service,
    organization_run_service as runs,
    transcript_service,
)
from app.services.errors import ServiceError
from tests.api_test_support import ApiIntegrationTest, confirmed_organization
from tests.api_test_support import confirmed_conversation


class TestReviewRegressions(ApiIntegrationTest):
    @pytest.fixture(autouse=True)
    def setup_review(self, api_test_context, monkeypatch):
        self.root = self.add_library_root(self.root_path / "fixtures")
        self.headers = self.auth_headers(include_client=True)
        self.audio_id = self.add_item("first")
        self.calls = []

        async def probe(*args, **kwargs):
            return LLMCapabilities(tool_calling=True)

        async def complete(**kwargs):
            self.calls.append(True)
            return {"choices": [{"message": self.message}]}

        monkeypatch.setattr("app.provider_runtime.probe_openai_compatible_capabilities", probe)
        monkeypatch.setattr("app.provider_runtime.call_openai_compatible_chat", complete)

    def add_item(self, name):
        return self.add_audio(self.root_path / "fixtures" / f"{name}.wav", root_id=self.root.id).id

    def revision(self, audio_id, start=0.0, end=1.0, *, timed=True):
        with Session(self.engine) as session:
            row = transcript_service.create_transcript_revision(
                session,
                session.get(AudioItem, audio_id),
                language=None,
                model_name=None,
                source_type="manual",
                full_text="syntheticmarker",
                segments=[
                    dict(segment_index=0, text="syntheticmarker", start_seconds=start, end_seconds=end)
                ]
                if timed
                else [],
            )
            session.flush()
            segment = session.exec(
                select(TranscriptSegment.id).where(TranscriptSegment.transcript_id == row.id)
            ).first()
            session.commit()
            return segment

    def llm(self):
        self.add_setting("llm.endpoint", "http://127.0.0.1:1/v1")
        self.add_setting("llm.model_name", "offline")

    def asr(self):
        self.add_setting("asr.provider", "external")
        self.add_setting("asr.external.endpoint", "http://127.0.0.1:2/v1")
        self.add_setting("asr.external.model_name", "offline")

    def organize(self, **options):
        with Session(self.engine) as session:
            run_id = runs.create_run(session, confirmed_organization(session, OrganizationRunCreate(options=options)))["id"]
            assert organization_tasks.claim_next_pending_run(session).id == run_id
        asyncio.run(organization_tasks.execute_run(run_id))
        with Session(self.engine) as session:
            return runs.get_run(session, run_id)

    def test_fill_missing_never_loads_llm(self, monkeypatch):
        self.revision(self.audio_id)
        missing_id = self.add_item("missing")
        self.asr()

        async def fake_asr(**kwargs):
            return {
                "language": "en",
                "model_name": "offline",
                "full_text": "syntheticmarker",
                "segments": [
                    dict(segment_index=0, start_seconds=0, end_seconds=1, text="syntheticmarker")
                ],
            }

        async def advance(_):
            await tasks._worker_iteration()

        monkeypatch.setattr("app.provider_runtime.transcribe_external_audio", fake_asr)
        from types import SimpleNamespace

        monkeypatch.setattr(organization_tasks, "asyncio", SimpleNamespace(sleep=advance))
        options = dict(
            transcribe_missing=True,
            generate_corrections=False,
            generate_tags=False,
            generate_description=False,
            generate_chapters=False,
        )
        info = self.client.post(
            "/organization-runs/preview", headers=self.headers, json={"options": options}
        ).json()
        assert info["asr_ids"] == [missing_id] and not info["llm_ids"]
        assert info["character_limit"] == 0 and "llm" not in info["providers"]
        result = self.organize(**options)
        assert result["status"] == "done" and not self.calls
        assert result["remote_characters"] == 0 and result["processed_count"] == 2
        assert all(item["source_transcript_id"] for item in result["targets"])

    def test_text_only_run_needs_no_llm(self):
        self.revision(self.audio_id, timed=False)
        result = self.organize()
        assert not self.calls and result["targets"][0]["status"] == "blocked"

    def suggestions(self):
        self.llm()
        segment = self.revision(self.audio_id)
        with Session(self.engine) as session:
            session.get(AudioItem, self.audio_id).description_user = "initial"
            session.commit()
        self.message = {
            "content": json.dumps({"description": {"text": "proposed", "segment_ids": [segment]}})
        }
        result = self.organize()
        step = next(row for row in result["steps"] if row["stage"] == "enrich")
        assert step["detail"] == {"prepared": 1, "attempted": 1, "completed": 1}
        assert result["proposals"][0]["audio_title"]
        assert result["proposals"][0]["original_value"] == {"text": "initial"}
        return result

    def test_description_conflict_rolls_back_cross_page_apply(self):
        first = self.audio_id
        self.audio_id = self.add_item("second")
        result = self.suggestions()
        run_id = result["id"]
        with Session(self.engine) as session:
            for i in range(51):
                item = runs.add_proposal(
                    session,
                    run_id=run_id,
                    audio_id=first,
                    kind="tag",
                    source_transcript_id=None,
                    source_segment_id=None,
                    original_value=None,
                    proposed_value={"name": f"generated-{i}", "tag_id": None, "matches_existing": False},
                    evidence=[],
                )
                item.status = "accepted"
            session.get(OrganizationProposal, result["proposals"][0]["id"]).status = "accepted"
            session.commit()
        with Session(self.engine) as other:
            other.get(AudioItem, self.audio_id).description_user = "manual"
            other.commit()
        response = self.client.post(
            f"/organization-runs/{run_id}/apply",
            headers=self.headers,
            json={**self.review_params(run_id), "categories": ["tag", "description"]},
        )
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "organization.description_conflict"
        with Session(self.engine) as session:
            from app.models import AudioTag

            assert session.get(AudioItem, self.audio_id).description_user == "manual"
            assert session.exec(select(AudioTag)).all() == []
            assert runs.get_run(session, run_id)["proposal_counts"] == {"accepted": 52}

    def test_review_resume_and_invalidation_do_not_resubmit_or_block_restore(self):
        run_id = self.suggestions()["id"]
        with Session(self.engine) as session:
            runs.cancel_run(session, run_id, expected_attempt=1)
            preview = runs.preview_retry(session, run_id)
            assert preview["resume_review"] and not preview["llm_ids"] and not preview["asr_ids"]
            assert (
                runs.retry_run(session, run_id, fingerprint=preview["fingerprint"])["status"]
                == "awaiting_review"
            )
            assert organization_tasks.claim_next_pending_run(session) is None
        assert len(self.calls) == 1
        self.revision(self.audio_id)
        with Session(self.engine) as session:
            from app.services.backup_service import active_task_counts

            result = runs.get_run(session, run_id)
            assert result["status"] == "done" and result["pending_review_count"] == 0
            assert result["proposal_counts"] == {"stale": 1}
            assert not any(active_task_counts(session))

    def test_confirmed_history_removal_releases_references_preserving_changes(self):
        run = self.suggestions()
        base = f"/organization-runs/{run['id']}"
        assert (
            self.client.request("DELETE", base + "?confirm=true", json=self.deletion_params(base), headers=self.headers).status_code
            == 409
        )
        proposal = run["proposals"][0]
        assert (
            self.client.request(
                "PATCH",
                f"/organization-proposals/{proposal['id']}",
                headers=self.headers,
                json={**self.review_params(proposal_id=proposal["id"]), "decision": "accepted"},
            ).status_code
            == 200
        )
        assert (
            self.client.post(
                base + "/apply", headers=self.headers, json={**self.review_params(run["id"]), "categories": ["description"]}
            ).status_code
            == 200
        )
        assert self.client.request("DELETE", base, json=self.deletion_params(base), headers=self.headers).status_code == 400
        transcript = f"/audio-items/{self.audio_id}/transcript"
        blocked = self.client.request("DELETE", transcript, json=self.deletion_params(transcript), headers=self.headers)
        assert blocked.status_code == 409
        assert blocked.json()["detail"]["params"] == {"run_id": run["id"]}
        assert (
            self.client.request("DELETE", base + "?confirm=true", json=self.deletion_params(base), headers=self.headers).status_code
            == 200
        )
        with Session(self.engine) as session:
            assert session.get(AudioItem, self.audio_id).description_user == "proposed"
            assert session.get(OrganizationRun, run["id"]) is None
            assert session.exec(select(Transcript)).one().is_current
        assert self.client.request("DELETE", transcript, json=self.deletion_params(transcript), headers=self.headers).status_code == 200
        assert (self.root_path / "fixtures" / "first.wav").exists()

    def ask(self):
        self.llm()
        with Session(self.engine) as session:
            conversation = agent_service.create_conversation(session, confirmed_conversation(session))
            run = agent_service.create_run(
                session, conversation["id"], AgentRunCreate(expected_scope_revision=conversation["scope_revision"], content="syntheticmarker")
            )
            assert agent_tasks.claim_next_pending_agent_run(session).id == run["id"]
        asyncio.run(agent_tasks.execute_agent_run(run["id"]))
        with Session(self.engine) as session:
            return agent_service.get_run(session, run["id"])

    @pytest.mark.parametrize("source_change", [True, False])
    def test_conflict_invalidates_plan_and_unblocks_conversation(self, source_change):
        self.revision(self.audio_id)
        self.message = {
            "tool_calls": [
                {
                    "function": {
                        "name": "propose_update_metadata",
                        "arguments": json.dumps({"audio_id": self.audio_id, "title_user": "suggested"}),
                    }
                }
            ]
        }
        run = self.ask()
        plan = run["operation_plan"]
        assert plan["source_revisions"][0]["audio_id"] == self.audio_id
        if source_change:
            self.revision(self.audio_id)
        with Session(self.engine) as session:
            if not source_change:
                session.get(AudioItem, self.audio_id).title_user = "manual"
                session.commit()
            with pytest.raises(ServiceError) as error:
                agent_operation_service.approve_and_execute(session, plan["id"], plan["fingerprint"])
            assert error.value.code == "agent.operation_target_stale"
            assert session.get(AudioItem, self.audio_id).title_user != "suggested"
            assert agent_operation_service.get_plan(session, plan["id"])["status"] == "failed"
            assert agent_service.create_run(
                session, run["conversation_id"], AgentRunCreate(expected_scope_revision=agent_service.get_conversation(session, run["conversation_id"])["scope_revision"], content="again")
            )

    @pytest.mark.parametrize("case", ["reversed", "mixed", "invented", "text", "metadata"])
    def test_first_publication_and_display_use_the_same_evidence_rules(self, case):
        if case == "metadata":
            with Session(self.engine) as session:
                from app.modules.retrieval.indexes import stage_index_refresh

                session.get(AudioItem, self.audio_id).title_user = "syntheticmarker"
                stage_index_refresh(session, self.audio_id)
                session.commit()
        else:
            self.revision(
                self.audio_id, start=2 if case in {"reversed", "mixed"} else 0, timed=case != "text"
            )
        if case == "mixed":
            self.revision(self.add_item("valid"))
        self.message = {"content": "claim [C1]" + {"mixed": " [C2]", "invented": " [C99]"}.get(case, "")}
        run = self.ask()
        message = run["message"]
        if case in {"metadata", "text"}:
            assert message["citations"][0]["evidence_kind"] == case
            assert message["citations"][0]["start_seconds"] is None
        else:
            assert not message["citations"] and message["content"] == agent_tasks.UNCITED_ANSWER
            with Session(self.engine) as session:
                from app.models import AgentMessage

                assert session.get(AgentMessage, message["id"]).content == agent_tasks.UNCITED_ANSWER

    def test_old_tasks_and_changed_destinations_never_redirect(self, monkeypatch):
        self.asr()
        preview = self.upload_params(audio_id=self.audio_id)
        with Session(self.engine) as session:
            session.get(Setting, "asr.external.endpoint").value = "http://127.0.0.1:3/v1"
            old = AITask(
                audio_id=self.audio_id,
                task_type="transcribe",
                status="pending",
                input_payload=json.dumps({"asr": {"provider": "faster_whisper"}}),
            )
            session.add(old)
            session.commit()
            task_id = old.id

        async def unexpected(**kwargs):
            pytest.fail("unexpected upload")

        monkeypatch.setattr("app.provider_runtime.transcribe_external_audio", unexpected)
        asyncio.run(tasks._worker_iteration())
        with Session(self.engine) as session:
            assert session.get(AITask, task_id).status == "failed"
        assert self.client.post(f"/ai-tasks/{task_id}/retry?expected_attempt=0", headers=self.headers).status_code == 400
        route = f"/audio-items/{self.audio_id}/transcribe"
        assert (
            self.client.post(
                route, headers=self.headers, params={"fingerprint": preview["fingerprint"]}
            ).status_code
            == 409
        )

    def test_cancel_after_partial_application_resumes_existing_review(self):
        run = self.suggestions()
        run_id = run["id"]
        with Session(self.engine) as session:
            item = runs.add_proposal(
                session,
                run_id=run_id,
                audio_id=self.audio_id,
                kind="tag",
                source_transcript_id=None,
                source_segment_id=None,
                original_value=None,
                proposed_value={"name": "synthetic", "tag_id": None, "matches_existing": False},
                evidence=[],
            )
            item.status = "accepted"
            session.commit()
        result = self.client.post(
            f"/organization-runs/{run_id}/apply", headers=self.headers, json={**self.review_params(run_id), "categories": ["tag"]}
        ).json()
        assert result["current_stage"] == "review"
        with Session(self.engine) as session:
            runs.cancel_run(session, run_id, expected_attempt=1)
            assert runs.preview_retry(session, run_id)["resume_review"]
            result = runs.retry_run(session, run_id, fingerprint=runs.preview_retry(session, run_id)["fingerprint"])
            assert result["status"] == "awaiting_review"
            assert result["attempt"] == 2
            review = next(step for step in result["steps"] if step["stage"] == "review")
            assert review["status"] == "running" and review["finished_at"] is None
            with pytest.raises(ServiceError, match="attempt changed"):
                runs.cancel_run(session, run_id, expected_attempt=1)
            assert result["proposal_counts"] == {"pending": 1, "applied": 1}
            assert organization_tasks.claim_next_pending_run(session) is None
        assert len(self.calls) == 1

    @pytest.mark.parametrize("reason", ["endpoint", "consent"])
    def test_queued_external_asr_checks_destination_again_at_execution_and_retry(
        self, reason, monkeypatch
    ):
        from app.modules.transcript.admission import preview_file, stage_transcription
        from app.services.media_paths import configured_media_roots

        self.asr()
        self.add_setting("asr.external.allow_remote_endpoint", "true")
        with Session(self.engine) as session:
            session.get(Setting, "asr.external.endpoint").value = "https://asr.example.test/v1"
            session.commit()
            expected = preview_file(configured_media_roots(session), session.get(AudioItem, self.audio_id))
            task = stage_transcription(session, self.audio_id, expected=expected)
            assert "api_key" not in task.input_payload
            task_id = task.id
            session.commit()
            if reason == "consent":
                session.get(Setting, "asr.external.allow_remote_endpoint").value = "false"
            else:
                session.get(Setting, "asr.external.endpoint").value = "http://127.0.0.1:3/v1"
            session.commit()

        async def unexpected(**kwargs):
            pytest.fail("unexpected upload")

        monkeypatch.setattr("app.provider_runtime.transcribe_external_audio", unexpected)
        asyncio.run(tasks._worker_iteration())
        with Session(self.engine) as session:
            assert session.get(AITask, task_id).status == "failed"
        retry = self.client.post(f"/ai-tasks/{task_id}/retry?expected_attempt=0", headers=self.headers)
        assert retry.status_code in (400, 409)
        assert retry.json()["detail"]["code"] == (
            "security.remote_asr_not_allowed" if reason == "consent" else "asr.destination_changed"
        )

    def test_probe_sends_only_an_explicit_synthetic_wav_to_loopback(self):
        import io
        import wave
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from threading import Thread

        uploads = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                uploads.append((self.path, body))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"text":"sample","segments":[{"text":"sample","start":0,"end":1}]}')

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.add_setting("asr.provider", "external")
                self.add_setting("asr.external.endpoint", f"http://127.0.0.1:{server.server_port}/v1")
                self.add_setting("asr.external.model_name", "offline")
                assert self.upload_params(audio_id=self.audio_id)
                assert not uploads
                response = self.client.post("/asr/probe", headers=self.headers)
                assert response.json() == {"has_segments": True}
            finally:
                server.shutdown()
                thread.join()
        [(path, body)] = uploads
        assert path == "/v1/audio/transcriptions"
        assert body.count(b"filename=") == 1 and b'filename="audux-tone.wav"' in body
        assert b"verbose_json" in body and b"first.wav" not in body
        with wave.open(io.BytesIO(body[body.index(b"RIFF") :])) as wav:
            assert wav.getnframes() == wav.getframerate() == 16000
