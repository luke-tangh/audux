"""Exercise real preview, claim and publication boundaries using synthetic inputs."""

import asyncio
import json
import os
import uuid
import wave
from pathlib import Path

import pytest
from app import (
    agent_tasks,
    db,
    organization_tasks,
    provider_runtime,
    scanner,
    task_handlers,
    tasks,
)
from app.models import AgentCitation, AITask, AudioItem, Transcript, TranscriptSegment
from app.modules.jobs import analysis
from app.modules.retrieval.indexes import citation_matches, stage_index_refresh
from app.schemas import (
    AgentRunCreate,
    AgentScope,
    OrganizationRunCreate,
    OrganizationRunOptions,
)
from app.search import search_audio_ids
from app.services import (
    agent_operation_service,
    agent_service,
    ai_service,
    archive_service,
    audio_service,
    organization_run_service,
    retrieval_service,
    transcript_service,
)
from app.services.errors import ServiceError
from app.settings_reader import ProviderSettings
from sqlalchemy import event, insert
from sqlmodel import Session, SQLModel, create_engine, select
from tests.api_test_support import ApiIntegrationTest, confirmed_organization
from tests.test_settings_service import asr_values, llm_values, update_settings_section


def tone(path: Path, value: int):
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, 8000, 0, "NONE", ""))
        output.writeframes(bytes([value, 0]) * 8000)
from tests.api_test_support import confirmed_conversation


class ConfirmedInputsFixture(ApiIntegrationTest):
    @pytest.fixture(autouse=True)
    def library(self, api_test_context):
        with Session(self.engine) as session:
            session.connection().exec_driver_sql("PRAGMA journal_mode=WAL")
        root = self.add_library_root(self.root_path / "audio")
        self.path = Path(root.path) / "a.wav"
        self.root_id = root.id
        tone(self.path, 0)
        with Session(self.engine) as session:
            scanner.scan_library_root(session, root.id)
            self.aid = session.exec(select(AudioItem.id)).one()
        self.url = f"/audio-items/{self.aid}"
        self.headers = self.auth_headers(include_client=True)
        self.endpoint = "http://127.0.0.1:8010/v1"
        for name, value in {
            "llm.endpoint": self.endpoint,
            "llm.model_name": "fixture",
            "asr.provider": "external",
            "asr.external.endpoint": self.endpoint,
            "asr.external.model_name": "fixture",
        }.items():
            self.add_setting(name, value)

    def revision(self):
        response = self.client.post(
            self.url + "/transcript",
            headers=self.headers,
            json={**self.transcript_target(self.aid), "source_type": "manual", "full_text": str(1)},
        )
        assert response.status_code == 200
        return response.json()["transcript"]

    def claim(self):
        with Session(self.engine) as session:
            return tasks._snapshot_task(tasks.claim_next_pending_task(session))

    def agent_run(self):
        with Session(self.engine) as session:
            conversation = agent_service.create_conversation(
                session, confirmed_conversation(session)
            )
            agent_service.create_run(
                session, conversation["id"], AgentRunCreate(expected_scope_revision=conversation["scope_revision"], content=str(1))
            )
            return agent_tasks.claim_next_pending_agent_run(session).id

    def batch(self, kind):
        return self.client.post(
            "/task-batches/preview",
            json={"result_revision": self.result_revision(), "kind": kind},
            headers=self.headers,
        ).json()

    def submit(self, plan):
        return self.client.post(
            f"/task-batches/{plan['batch_id']}/submit", headers=self.headers
        ).json()


class TestConfirmedInputs(ConfirmedInputsFixture):
    def test_provider_snapshot_binds_address_and_revision(self, monkeypatch):
        read = ProviderSettings.read

        def switch(session, kind):
            snapshot = read(session, kind)
            monkeypatch.setattr(ProviderSettings, "read", read)
            with Session(self.engine) as other:
                update_settings_section(other, "llm", llm_values())
            return snapshot

        monkeypatch.setattr(ProviderSettings, "read", staticmethod(switch))
        plan = self.client.post(
            self.url + "/analysis-preview", headers=self.headers, params=self.media_params(self.aid)
        ).json()
        assert plan["endpoint"] == self.endpoint
        response = self.client.post(
            self.url + "/analyze",
            headers=self.headers,
            params={"fingerprint": plan["fingerprint"]},
        )
        assert response.status_code == 409

    def test_asr_key_is_from_checked_snapshot(self, monkeypatch):
        with Session(self.engine) as session:
            revision = ProviderSettings.read(session, "asr").revision
        original = provider_runtime.get_external_asr_api_key

        def switch(settings):
            with Session(self.engine) as other:
                update_settings_section(
                    other,
                    "asr",
                    asr_values(
                        **{
                            "asr.external.endpoint": "http://127.0.0.1:8011/v1",
                            "asr.external.model_name": "other",
                            "asr.external.api_key": uuid.uuid4().hex,
                        }
                    ),
                    credential="replace",
                )
            return original(settings)

        monkeypatch.setattr(provider_runtime, "get_external_asr_api_key", switch)
        assert not provider_runtime._external_key(self.endpoint, revision)
        with pytest.raises(ServiceError):
            provider_runtime._external_key(self.endpoint, revision)

    def test_agent_requires_queued_revision_on_provider_load(self, monkeypatch):
        rid = self.agent_run()
        original = agent_tasks.current_scope

        def switch(session, run_id):
            with Session(self.engine) as other:
                update_settings_section(other, "llm", llm_values())
            return original(session, run_id)

        monkeypatch.setattr(agent_tasks, "current_scope", switch)
        with pytest.raises(ServiceError) as stale:
            agent_tasks._load_agent_run_context(rid)
        assert stale.value.code == "ai.provider_changed"

    def test_batch_and_single_reject_replacement_but_other_rows_proceed(self):
        self.add_audio(self.path.with_name("b.wav"), root_id=self.root_id)
        fingerprint = self.upload_params(audio_id=self.aid)
        plan = self.batch("transcribe")
        tone(self.path, 1)
        response = self.client.post(
            self.url + "/transcribe", headers=self.headers, params=fingerprint
        )
        assert response.status_code == 409
        result = self.submit(plan)
        assert result["created"] == 1
        assert result["errors"] == [
            {"audio_id": self.aid, "error": "audio.media_changed"}
        ]

    def test_preview_reads_configured_roots_once_for_all_files(self):
        for i in range(5):
            self.add_audio(self.path.with_name(f"item{i}.wav"), root_id=self.root_id)
        lookups = []

        @event.listens_for(self.engine, "before_cursor_execute")
        def count(_conn, _cursor, statement, *_):
            if "library_roots.path" in statement and "FROM library_roots" in statement:
                lookups.append(statement)

        assert self.batch("transcribe")["count"] == 6
        assert len(lookups) == 1
        lookups.clear()
        with Session(self.engine) as session:
            payload = OrganizationRunCreate(
                options=OrganizationRunOptions(transcribe_missing=True)
            )
            assert (
                len(organization_run_service.preview_run(session, payload)["asr_ids"])
                == 6
            )
        assert len(lookups) == 1

    def test_agent_cannot_queue_replaced_file(self):
        rid = self.agent_run()
        with Session(self.engine) as session:
            plan = agent_operation_service.create_plan_from_proposals(
                session,
                rid,
                [
                    {
                        "tool_name": "queue_transcription",
                        "arguments": {"audio_ids": [self.aid]},
                    }
                ],
            )
            tone(self.path, 1)
            with pytest.raises(ServiceError) as changed:
                agent_operation_service.approve_and_execute(
                    session, plan["id"], plan["fingerprint"]
                )
            assert changed.value.code == "audio.media_changed"
            assert not session.exec(select(AITask)).all()

    @pytest.mark.parametrize("after_create", [False, True])
    def test_organization_binds_file_through_dispatch(self, after_create):
        payload = OrganizationRunCreate(
            options=OrganizationRunOptions(transcribe_missing=True)
        )
        with Session(self.engine) as session:
            payload.preview_fingerprint = organization_run_service.preview_run(
                session, payload
            )["fingerprint"]
            if not after_create:
                tone(self.path, 1)
                with pytest.raises(ServiceError):
                    organization_run_service.create_run(session, payload)
                return
            organization_run_service.create_run(session, payload)
            rid = organization_tasks.claim_next_pending_run(session).id
        tone(self.path, 1)
        organization_tasks._preflight_batch(rid, 0, 0, 0)
        assert not organization_tasks._attach_tasks(rid, (self.aid,))
        with Session(self.engine) as session:
            assert not session.exec(select(AITask)).all()

    @pytest.mark.parametrize("chunked", [False, True])
    @pytest.mark.parametrize("failure", [None, OSError, asyncio.CancelledError])
    def test_upload_consumes_only_verified_bytes_and_removes_copy(
        self, monkeypatch, chunked, failure
    ):
        self.add_setting("asr.external.chunking_enabled", str(chunked).lower())
        original = self.path.read_bytes()
        response = self.client.post(
            self.url + "/transcribe",
            headers=self.headers,
            params=self.upload_params(audio_id=self.aid),
        )
        assert response.status_code == 200
        copies = []

        async def consume(file_path, **kwargs):
            tone(self.path, 1)
            path = Path(file_path)
            copies.append(path)
            assert path.read_bytes() == original
            assert path != self.path
            assert path.name == "audio.wav"
            assert not path.stat().st_mode & 0o222
            tone(self.path, 0)
            if failure:
                raise failure()
            return {"full_text": str(2)}

        target = (
            "transcribe_external_audio_chunked"
            if chunked
            else "transcribe_external_audio"
        )
        monkeypatch.setattr(provider_runtime, target, consume)
        task = self.claim()
        if failure:
            with pytest.raises(failure):
                asyncio.run(task_handlers.handle_transcribe_task(task))
        else:
            asyncio.run(task_handlers.handle_transcribe_task(task))
        assert copies and not copies[0].parent.exists()
        with Session(self.engine) as session:
            revisions = session.exec(select(Transcript)).all()
            if failure:
                assert not revisions
            else:
                assert len(revisions) == 1
                assert revisions[0].audio_id == self.aid
                assert revisions[0].media_version == task.input_payload["media_version"]
                assert session.get(AITask, task.id).status == "done"

    @pytest.mark.parametrize("when", ["preview", "queued", "retry"])
    def test_analysis_never_adds_new_text_after_confirmation(self, when):
        plan = self.batch("analyze")
        assert plan["limits"] == analysis.LIMITS
        if when == "preview":
            self.revision()
            assert self.submit(plan)["errors"][0]["error"] == "ai.source_changed"
            return
        tid = self.submit(plan)["task_ids"][0]
        if when == "retry":
            with Session(self.engine) as session:
                ai_service.cancel_ai_task(session, tid, 0)
        self.revision()
        with Session(self.engine) as session, pytest.raises(ServiceError) as changed:
            if when == "queued":
                task_handlers._prepare_analysis(self.claim())
            else:
                ai_service.retry_ai_task(session, tid, expected_attempt=0)
        assert changed.value.code == "ai.source_changed"

    def test_single_analysis_rechecks_metadata_before_calling_provider(
        self, monkeypatch
    ):
        plan = self.client.post(
            self.url + "/analysis-preview", headers=self.headers, params=self.media_params(self.aid)
        ).json()
        assert plan["limits"] == analysis.LIMITS
        response = self.client.post(
            self.url + "/analyze",
            params={"fingerprint": plan["fingerprint"]},
            headers=self.headers,
        )
        assert response.status_code == 200
        with Session(self.engine) as session:
            audio_service.update_audio_item(session, self.aid, {"author_user": "new"})

        async def unexpected_call(**kwargs):
            pytest.fail("provider received unconfirmed metadata")

        monkeypatch.setattr(
            provider_runtime, "call_openai_compatible_chat", unexpected_call
        )
        with pytest.raises(ServiceError) as changed:
            asyncio.run(task_handlers.handle_analyze_task(self.claim()))
        assert changed.value.code == "ai.source_changed"

    @pytest.mark.parametrize("explicit_title", [False, True])
    def test_rename_invalidates_analysis_only_if_effective_title_changes(
        self, explicit_title
    ):
        if explicit_title:
            with Session(self.engine) as session:
                audio_service.update_audio_item(
                    session, self.aid, {"title_user": "fixed"}
                )
        tid = self.submit(self.batch("analyze"))["task_ids"][0]
        task = self.claim()
        _, _, source = task_handlers._prepare_analysis(task)
        task_handlers._publish_analysis(
            task, source, json.dumps({"description": "marker"})
        )
        self.path.rename(self.path.with_name("b.wav"))
        with Session(self.engine) as session:
            scanner.scan_library_root(session, self.root_id)
            audio = session.get(AudioItem, self.aid)
            shown = audio_service.get_audio_ai_suggestions(session, self.aid)
            assert (
                audio.analysis_task_id
                == shown["task_id"]
                == (tid if explicit_title else None)
            )
            assert audio.description_ai == ("marker" if explicit_title else None)
            assert audio.ai_status == ("done" if explicit_title else "none")
            assert search_audio_ids(session, "marker") == (
                [self.aid] if explicit_title else []
            )

    def test_effective_analysis_follows_publication_and_metadata(self):
        with Session(self.engine) as session:
            first = self.submit(self.batch("analyze"))["task_ids"][0]
            ai_service.cancel_ai_task(session, first, 0)
            second = self.submit(self.batch("analyze"))["task_ids"][0]
        for tid in (second, first):
            if tid == first:
                with Session(self.engine) as session:
                    ai_service.retry_ai_task(session, first, expected_attempt=0)
            task = self.claim()
            _, _, source = task_handlers._prepare_analysis(task)
            task_handlers._publish_analysis(
                task, source, json.dumps({"description": str(tid), "tags": [str(tid)]})
            )
        with Session(self.engine) as session:
            shown = audio_service.get_audio_ai_suggestions(session, self.aid)
            assert shown["task_id"] == first and shown["tags"] == [str(first)]
            audio_service.update_audio_item(
                session, self.aid, {"title_user": "changed"}
            )
            assert not audio_service.get_audio_ai_suggestions(session, self.aid)["tags"]
            assert session.get(AudioItem, self.aid).description_ai is None

    def test_edit_cannot_reactivate_another_media_version(self, monkeypatch):
        old = self.revision()
        next_path = self.path.with_name("b.wav")
        tone(next_path, 1)
        claim = transcript_service.lock_media

        def replace_before_claim(session, audio, **kwargs):
            with Session(self.engine) as other:
                audio_service.relocate_audio_item(other, self.aid, str(next_path), **self.location_params(self.aid))
            return claim(session, audio, **kwargs)

        monkeypatch.setattr(transcript_service, "lock_media", replace_before_claim)
        with Session(self.engine) as session:
            with pytest.raises(ServiceError) as conflict:
                transcript_service.update_transcript(
                    session, self.aid, str(2), old["updated_at"]
                )
            assert conflict.value.status_code == 409
            assert not session.exec(
                select(Transcript).where(Transcript.is_current.is_(True))
            ).all()
            assert not search_audio_ids(session, str(1))

    @pytest.mark.parametrize("strategy", ["sampled", "full"])
    def test_rescan_preserves_rename_and_detects_equal_length_replacement(
        self, strategy
    ):
        self.add_setting("scanner.hash_strategy", strategy)
        old = self.revision()
        with Session(self.engine) as session:
            audio = session.get(AudioItem, self.aid)
            audio.last_position_seconds = 0.5
            session.commit()
            scanner.scan_library_root(session, self.root_id)
            path = self.path.rename(self.path.with_name("b.wav"))
            scanner.scan_library_root(session, self.root_id)
            session.refresh(audio)
            assert audio.file_name == path.name and audio.last_position_seconds == 0.5
            assert (
                transcript_service.get_transcript(session, self.aid)["transcript"]["id"]
                == old["id"]
            )
            before = path.stat()
            tone(self.path, 1)
            os.utime(self.path, ns=(before.st_atime_ns, before.st_mtime_ns))
            self.path.replace(path)
            scanner.scan_library_root(session, self.root_id)
            session.refresh(audio)
            assert (
                audio.last_position_seconds == 0 and audio.transcript_status == "none"
            )
            assert not session.get(Transcript, old["id"]).is_current

    def test_archive_uses_one_snapshot_strips_settings_and_checks_media(
        self, monkeypatch
    ):
        self.revision()
        monkeypatch.setattr(
            archive_service, "ARCHIVES_DIR", self.root_path / "archives"
        )
        monkeypatch.setattr(archive_service, "IMPORTS_DIR", self.root_path / "imports")
        original = archive_service._relative_locator
        other_path = self.path.with_name("b.wav")
        tone(other_path, 1)

        def switch(audio, roots):
            with Session(self.engine) as other:
                audio_service.relocate_audio_item(other, self.aid, str(other_path), **self.location_params(self.aid))
            self.revision()
            return original(audio, roots)

        monkeypatch.setattr(archive_service, "_relative_locator", switch)
        with Session(self.engine) as session:
            organization_run_service.create_run(session, confirmed_organization(session, OrganizationRunCreate()))
            record = archive_service.create_archive(session)
        data = (archive_service.ARCHIVES_DIR / record["file_name"]).read_bytes()
        manifest, payload = archive_service._read_archive(data)
        assert self.endpoint not in json.dumps(payload)
        fresh = create_engine("sqlite://")
        SQLModel.metadata.create_all(fresh)
        db.create_current_schema_objects(fresh)
        with Session(fresh) as session:
            plan = archive_service.import_dry_run(session, data)
            assert plan["can_import"]
            archive_service.execute_import(
                session, plan["archive_id"], plan["fingerprint"]
            )
            current = session.exec(select(Transcript)).one()
            assert (
                current.is_current
                and current.media_version
                == session.get(AudioItem, self.aid).media_version
            )
        fresh.dispose()
        payload["tables"]["transcripts"][0]["media_version"] = "mismatch"
        with pytest.raises(ServiceError) as error:
            archive_service._validate_archive_payload(manifest, payload)
        assert error.value.code == "archive.invalid"

    def test_metadata_search_uses_tokenizer_and_bounded_queries(self):
        old = self.revision()
        with Session(self.engine) as session:
            audio = session.get(AudioItem, self.aid)
            audio.title_user, audio.author_user = "Café", "Alice"
            session.execute(
                insert(TranscriptSegment),
                [
                    dict(
                        transcript_id=old["id"],
                        segment_index=i,
                        start_seconds=i,
                        end_seconds=i + 1,
                        text=str(i),
                    )
                    for i in range(10000)
                ],
            )
            stage_index_refresh(session, self.aid)
            session.commit()
            statements = []

            @event.listens_for(self.engine, "before_cursor_execute")
            def count(_conn, _cursor, statement, *_):
                if (
                    "FROM segment_search_index" in statement
                    or "FROM search_index" in statement
                ):
                    statements.append(statement)

            scope = AgentScope(kind="audio", audio_id=self.aid)
            matches = retrieval_service.search_segments(session, "cafe", scope)["items"]
            assert len(statements) <= 4
            assert (
                [row["audio_id"] for row in matches]
                == search_audio_ids(session, "cafe")
                == [self.aid]
            )
            assert matches[0]["matched_fields"] == ["title"]
            mixed = retrieval_service.search_segments(session, "cafe Alice", scope)[
                "items"
            ]
            assert mixed[0]["matched_fields"] == ["title", "author"]
            cross = retrieval_service.search_segments(session, "cafe 1", scope)["items"]
            assert cross[0]["matched_fields"] == ["title", "transcript"]
            citation = AgentCitation(
                audio_id=self.aid,
                metadata_fields=json.dumps(mixed[0]["matched_fields"]),
                metadata_digest=mixed[0]["metadata_digest"],
            )
            assert citation_matches(session, citation)
            audio_service.update_audio_item(
                session, self.aid, {"title_user": "changed"}
            )
            assert not citation_matches(session, citation)
