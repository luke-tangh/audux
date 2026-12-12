import asyncio
import json

import pytest
from sqlmodel import Session, select

from tests.api_test_support import ApiIntegrationTest
from app import tasks
from app.models import AITask, AudioItem, Transcript
from app.modules.transcript import admission
from app.services import external_asr_service
from app.services import whisper_component_service


class TestTaskApiLifecycle(ApiIntegrationTest):
    @pytest.fixture(autouse=True)
    def setup_audio_item(self, api_test_context):
        self.library = self.root_path / "library"
        self.library_root = self.add_library_root(self.library)
        self.audio = self.add_audio(
            self.library / "task-audio.mp3",
            root_id=self.library_root.id,
        )

    def test_batch_task_status_is_bounded_and_omits_missing_ids(self):
        def request(ids):
            return self.client.post(
                "/audio-items/batch/task-status",
                json={"audio_ids": ids},
                headers=self.auth_headers(include_client=True),
            )

        response = request([self.audio.id, self.audio.id, self.audio.id + 1])
        assert response.status_code == 200, response.text
        assert response.json() == [
            {"id": self.audio.id, "transcript_status": "none", "ai_status": "none"}
        ]
        assert request(list(range(1, 502))).status_code == 422

    def test_settings_and_asr_ai_create_cancel_retry_lifecycle(self):
        settings = {
            "asr.provider": "external",
            "asr.external.endpoint": "http://127.0.0.1:9999/v1",
            "asr.external.model_name": "mock-asr",
            "asr.external.api_key": "asr-secret-value",
            "asr.external.language": "zh",
            "asr.external.timestamp_policy": "required",
            "asr.external.timeout": "30",
            "llm.endpoint": "http://127.0.0.1:9998/v1",
            "llm.model_name": "mock-llm",
            "llm.api_key": "llm-secret-value",
        }

        for key, value in settings.items():
            response = self.put_setting(key, value)
            assert response.status_code == 200, response.text

        unauthorized_settings = self.client.get("/settings")
        assert unauthorized_settings.status_code == 401

        listed_settings = self.client.get(
            "/settings",
            headers=self.auth_headers(),
        )
        assert listed_settings.status_code == 200
        returned = {
            row["key"]: row["value"]
            for row in listed_settings.json()
        }
        assert returned['asr.external.api_key'] == 'asr-secret-value'
        assert returned['llm.api_key'] == 'llm-secret-value'

        transcribe = self.client.post(
            f"/audio-items/{self.audio.id}/transcribe",
            headers=self.auth_headers(include_client=True),
        )
        assert transcribe.status_code == 200, transcribe.text
        transcribe_body = transcribe.json()
        assert transcribe_body['status'] == 'pending'
        assert transcribe_body['task_type'] == 'transcribe'
        assert 'asr-secret-value' not in transcribe_body['input_payload']
        assert 'api_key' not in json.loads(transcribe_body['input_payload'])['asr']

        cancel_transcribe = self.client.post(
            f"/ai-tasks/{transcribe_body['id']}/cancel",
            headers=self.auth_headers(include_client=True),
        )
        assert cancel_transcribe.status_code == 200
        assert cancel_transcribe.json()['status'] == 'canceled'

        retry_transcribe = self.client.post(
            f"/ai-tasks/{transcribe_body['id']}/retry",
            headers=self.auth_headers(include_client=True),
        )
        assert retry_transcribe.status_code == 200, retry_transcribe.text
        assert retry_transcribe.json()['status'] == 'pending'
        assert retry_transcribe.json()['retry_count'] == 1

        with Session(self.engine) as session:
            task = session.get(AITask, transcribe_body["id"])
            task.status = "running"
            session.add(task)
            audio = session.get(AudioItem, self.audio.id)
            audio.transcript_status = "running"
            session.add(audio)
            session.commit()

        request_cancel = self.client.post(
            f"/ai-tasks/{transcribe_body['id']}/cancel",
            headers=self.auth_headers(include_client=True),
        )
        assert request_cancel.status_code == 200
        assert request_cancel.json()['status'] == 'cancel_requested'

        analyze = self.client.post(
            f"/audio-items/{self.audio.id}/analyze",
            headers=self.auth_headers(include_client=True),
        )
        assert analyze.status_code == 200, analyze.text
        analyze_body = analyze.json()
        assert analyze_body['status'] == 'pending'
        assert analyze_body['task_type'] == 'analyze'
        assert 'llm-secret-value' not in analyze_body['input_payload']

        cancel_analyze = self.client.post(
            f"/ai-tasks/{analyze_body['id']}/cancel",
            headers=self.auth_headers(include_client=True),
        )
        assert cancel_analyze.status_code == 200
        assert cancel_analyze.json()['status'] == 'canceled'

        retry_analyze = self.client.post(
            f"/ai-tasks/{analyze_body['id']}/retry",
            headers=self.auth_headers(include_client=True),
        )
        assert retry_analyze.status_code == 200, retry_analyze.text
        assert retry_analyze.json()['status'] == 'pending'
        assert retry_analyze.json()['retry_count'] == 1

        with Session(self.engine) as session:
            stored_audio = session.get(AudioItem, self.audio.id)
            assert stored_audio.transcript_status == 'cancel_requested'
            assert stored_audio.ai_status == 'pending'

    def test_batch_task_admission_deduplicates_and_reports_missing_audio(self):
        settings = {
            "asr.provider": "external",
            "asr.external.endpoint": "http://127.0.0.1:9999/v1",
            "asr.external.model_name": "mock-asr",
            "llm.endpoint": "http://127.0.0.1:9998/v1",
            "llm.model_name": "mock-llm",
        }
        for key, value in settings.items():
            assert self.put_setting(key, value).status_code == 200

        transcribe = self.client.post(
            "/audio-items/batch/transcribe",
            headers=self.auth_headers(include_client=True),
            json={"audio_ids": [self.audio.id, self.audio.id, 999_999]},
        )
        assert transcribe.status_code == 200, transcribe.text
        transcribe_body = transcribe.json()
        assert transcribe_body["created"] == 1
        assert transcribe_body["skipped"] == 1
        assert transcribe_body["errors"] == [
            {"audio_id": 999_999, "error": "Audio not found"}
        ]
        assert len(transcribe_body["task_ids"]) == 1
        assert transcribe_body["privacy_warning"] is None
        assert transcribe_body["privacy_warning_code"] is None

        analyze = self.client.post(
            "/audio-items/batch/analyze",
            headers=self.auth_headers(include_client=True),
            json={"audio_ids": [self.audio.id]},
        )
        assert analyze.status_code == 200, analyze.text
        assert analyze.json()["created"] == 1
        assert analyze.json()["privacy_warning"] is None

        with Session(self.engine) as session:
            stored_audio = session.get(AudioItem, self.audio.id)
            tasks_for_audio = session.exec(
                select(AITask).where(AITask.audio_id == self.audio.id)
            ).all()
            assert stored_audio.transcript_status == "pending"
            assert stored_audio.ai_status == "pending"
            assert {task.task_type for task in tasks_for_audio} == {
                "transcribe",
                "analyze",
            }

    @pytest.mark.parametrize(
        "audio_ids",
        [[], [0], list(range(1, 502))],
    )
    def test_batch_task_admission_rejects_invalid_request_sizes(self, audio_ids):
        response = self.client.post(
            "/audio-items/batch/transcribe",
            headers=self.auth_headers(include_client=True),
            json={"audio_ids": audio_ids},
        )
        assert response.status_code == 422

    def test_missing_file_is_marked_only_inside_the_library(self):
        path = self.library / "task-audio.mp3"
        path.unlink()
        headers = self.auth_headers(include_client=True)
        url = f"/audio-items/{self.audio.id}/transcribe"
        assert self.client.post(url, headers=headers).json()["detail"]["code"] == "audio.file_missing"
        with Session(self.engine) as session:
            audio = session.get(AudioItem, self.audio.id)
            assert audio.is_missing
            audio.file_path = str(self.root_path / "outside.mp3")
            audio.is_missing = False
            session.commit()
        assert self.client.post(url, headers=headers).json()["detail"]["code"] == "audio.outside_library"
        with Session(self.engine) as session:
            assert not session.get(AudioItem, self.audio.id).is_missing

    def test_detached_audio_blocked_for_batch_retry_and_worker(self, monkeypatch):
        for key, value in {
            "asr.provider": "external",
            "asr.external.endpoint": "http://127.0.0.1:9999/v1",
            "asr.external.model_name": "fixture",
        }.items():
            self.add_setting(key, value)
        headers = self.auth_headers(include_client=True)
        queued = self.client.post(f"/audio-items/{self.audio.id}/transcribe", headers=headers).json()
        with Session(self.engine) as session:
            from app.services.library_service import delete_library_root
            delete_library_root(session, self.library_root.id)
        called = []

        async def record(**kwargs):
            called.append(True)

        monkeypatch.setattr("app.task_handlers.transcribe_external_audio", record)
        asyncio.run(tasks._worker_iteration())
        assert not called
        with Session(self.engine) as session:
            assert session.get(AITask, queued["id"]).error_code == "audio.outside_library"
        retry = self.client.post(f"/ai-tasks/{queued['id']}/retry", headers=headers)
        assert retry.json()["detail"]["code"] == "audio.outside_library"
        batch = self.client.post("/audio-items/batch/transcribe", headers=headers, json={"audio_ids": [self.audio.id]})
        assert batch.json()["created"] == 0
        assert batch.json()["errors"][0]["audio_id"] == self.audio.id

    def test_analyze_prompt_respects_independent_output_language(self):
        context = {
            "title": "Example",
            "author": "Author",
            "album": "Album",
            "existing_description": "",
            "duration_seconds": 60,
            "language": "en",
        }

        english_prompt = tasks._build_analyze_prompt(context, "Hello", "en")
        chinese_prompt = tasks._build_analyze_prompt(context, "Hello", "zh-CN")
        automatic_prompt = tasks._build_analyze_prompt(context, "Hello", "auto")

        assert "Use English for description and tags" in english_prompt
        assert "description 和 tags 使用简体中文" in chinese_prompt
        assert "主要语言" in automatic_prompt
        assert '"language": "ISO 639-1 code"' in english_prompt

    def test_local_transcribe_requires_optional_whisper_component(self, monkeypatch):
        monkeypatch.setattr(
            admission,
            "is_whisper_companion_available",
            lambda: False,
        )

        response = self.client.post(
            f"/audio-items/{self.audio.id}/transcribe",
            headers=self.auth_headers(include_client=True),
        )

        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "asr.component_missing"

    def test_whisper_component_api_is_protected_and_starts_install(self, monkeypatch):
        status = {
            "status": "not_installed",
            "available": False,
            "source": None,
            "app_version": "0.5.0-beta.1",
            "target": "test-target",
            "downloaded_bytes": 0,
            "total_bytes": None,
            "error_message": None,
        }
        monkeypatch.setattr(
            whisper_component_service,
            "get_whisper_component_status",
            lambda: status,
        )
        monkeypatch.setattr(
            whisper_component_service,
            "start_whisper_component_install",
            lambda: {**status, "status": "downloading"},
        )

        unauthorized = self.client.get("/asr/whisper-component")
        assert unauthorized.status_code == 401

        listed = self.client.get(
            "/asr/whisper-component",
            headers=self.auth_headers(),
        )
        assert listed.status_code == 200
        assert listed.json()["target"] == "test-target"

        missing_client_header = self.client.post(
            "/asr/whisper-component/install",
            headers=self.auth_headers(),
        )
        assert missing_client_header.status_code == 403

        started = self.client.post(
            "/asr/whisper-component/install",
            headers=self.auth_headers(include_client=True),
        )
        assert started.status_code == 200
        assert started.json()["status"] == "downloading"

    def test_external_preprocessing_status_is_protected(self, monkeypatch):
        monkeypatch.setattr(
            external_asr_service,
            "get_preprocessing_status",
            lambda: {
                "available": False,
                "ffmpeg_available": True,
                "ffprobe_available": False,
                "vad_available": True,
                "vad_model_available": True,
                "vad_runtime_version": "1.29.0",
                "vad_provider": "CPUExecutionProvider",
                "vad_model": "silero_vad_16k_op15.onnx",
                "vad_error": None,
                "missing": ["ffprobe"],
            },
        )

        unauthorized = self.client.get("/asr/external-preprocessing")
        assert unauthorized.status_code == 401

        response = self.client.get(
            "/asr/external-preprocessing",
            headers=self.auth_headers(),
        )
        assert response.status_code == 200
        assert response.json()["missing"] == ["ffprobe"]


class TestInterruptedTaskRecovery(ApiIntegrationTest):
    def test_restart_recovery_reconciles_failed_canceled_and_completed_tasks(self):
        library = self.root_path / "library"
        root = self.add_library_root(library)

        failed_audio = self.add_audio(
            library / "failed.mp3",
            root_id=root.id,
            transcript_status="running",
        )
        canceled_audio = self.add_audio(
            library / "canceled.mp3",
            root_id=root.id,
            ai_status="cancel_requested",
        )
        completed_asr_audio = self.add_audio(
            library / "completed-asr.mp3",
            root_id=root.id,
            transcript_status="running",
        )
        completed_ai_audio = self.add_audio(
            library / "completed-ai.mp3",
            root_id=root.id,
            ai_status="running",
        )

        with Session(self.engine) as session:
            rows = [
                AITask(
                    audio_id=failed_audio.id,
                    task_type="transcribe",
                    status="running",
                ),
                AITask(
                    audio_id=canceled_audio.id,
                    task_type="analyze",
                    status="cancel_requested",
                ),
                AITask(
                    audio_id=completed_asr_audio.id,
                    task_type="transcribe",
                    status="running",
                ),
                AITask(
                    audio_id=completed_ai_audio.id,
                    task_type="analyze",
                    status="running",
                    output_payload=json.dumps(
                        {
                            "description": "already committed",
                            "tags": ["done"],
                        }
                    ),
                ),
            ]
            session.add_all(rows)
            completed_revision = Transcript(
                audio_id=completed_asr_audio.id,
                full_text="completed transcript",
                status="done",
            )
            session.add(completed_revision)
            session.flush()
            rows[2].output_payload = json.dumps({"revision_id": completed_revision.id})
            session.commit()
            task_ids = [row.id for row in rows]

        recovered = tasks.recover_interrupted_tasks()
        assert recovered == 4

        with Session(self.engine) as session:
            recovered_tasks = [
                session.get(AITask, task_id)
                for task_id in task_ids
            ]
            assert [row.status for row in recovered_tasks] == ['failed', 'canceled', 'done', 'done']
            assert 'backend restart' in recovered_tasks[0].error_message
            assert recovered_tasks[0].error_code == 'task.interrupted'
            assert recovered_tasks[0].error_params == '{}'
            assert recovered_tasks[0].finished_at is not None
            assert recovered_tasks[1].finished_at is not None

            assert session.get(AudioItem, failed_audio.id).transcript_status == 'failed'
            assert session.get(AudioItem, canceled_audio.id).ai_status == 'canceled'
            assert session.get(AudioItem, completed_asr_audio.id).transcript_status == 'done'
            assert session.get(AudioItem, completed_ai_audio.id).ai_status == 'done'

    @pytest.mark.parametrize("status,expected", [("running", "failed"), ("cancel_requested", "canceled")])
    def test_previous_revision_cannot_complete_interrupted_attempt(self, status, expected):
        audio = self.add_audio(self.root_path / "repeat.mp3", root_id=None, transcript_status=status)
        with Session(self.engine) as session:
            session.add(Transcript(audio_id=audio.id, full_text="old result"))
            session.add(AITask(audio_id=audio.id, task_type="transcribe", status=status))
            session.commit()
        assert tasks.recover_interrupted_tasks() == 1
        with Session(self.engine) as session:
            assert session.exec(select(AITask.status)).one() == expected
            assert session.exec(select(Transcript.full_text)).one() == "old result"
            assert session.get(AudioItem, audio.id).transcript_status == expected
