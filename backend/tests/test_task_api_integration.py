import asyncio
import json

import pytest
from sqlmodel import Session, select

from tests.api_test_support import ApiIntegrationTest
from app import task_handlers, tasks
from app.models import AITask, AudioItem, Transcript
from app.services import external_asr_service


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
            self.add_setting(key, value)

        unauthorized_settings = self.client.get("/settings")
        assert unauthorized_settings.status_code == 401

        listed_settings = self.client.get(
            "/settings",
            headers=self.auth_headers(),
        )
        assert listed_settings.status_code == 200
        assert not any(row["key"].startswith(("llm.", "asr.")) for row in listed_settings.json())
        for section in ["asr", "llm"]:
            response = self.client.get("/settings/" + section, headers=self.auth_headers())
            assert any(
                row["key"].endswith(".has_api_key") and row["value"] == "true" for row in response.json()["items"]
            )
            assert not any(row["key"].endswith(".api_key") for row in response.json()["items"])

        transcribe = self.client.post(
            f"/audio-items/{self.audio.id}/transcribe",
            params=self.upload_params(audio_id=self.audio.id),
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
            params={"expected_attempt": 0},
            headers=self.auth_headers(include_client=True),
        )
        assert cancel_transcribe.status_code == 200
        assert cancel_transcribe.json()['status'] == 'canceled'

        retry_transcribe = self.client.post(
            f"/ai-tasks/{transcribe_body['id']}/retry",
            params={**self.upload_params(task_id=transcribe_body["id"]), "expected_attempt": 0},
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
            params={"expected_attempt": 1},
            headers=self.auth_headers(include_client=True),
        )
        assert request_cancel.status_code == 200
        assert request_cancel.json()['status'] == 'cancel_requested'

        analyze = self.client.post(
            f"/audio-items/{self.audio.id}/analyze",
            params={
                "fingerprint": self.client.post(
                    f"/audio-items/{self.audio.id}/analysis-preview", headers=self.auth_headers(include_client=True), params=self.media_params(self.audio.id)
                ).json()["fingerprint"]
            },
            headers=self.auth_headers(include_client=True),
        )
        assert analyze.status_code == 200, analyze.text
        analyze_body = analyze.json()
        assert analyze_body['status'] == 'pending'
        assert analyze_body['task_type'] == 'analyze'
        assert 'llm-secret-value' not in analyze_body['input_payload']

        cancel_analyze = self.client.post(
            f"/ai-tasks/{analyze_body['id']}/cancel",
            params={"expected_attempt": 0},
            headers=self.auth_headers(include_client=True),
        )
        assert cancel_analyze.status_code == 200
        assert cancel_analyze.json()['status'] == 'canceled'

        retry_analyze = self.client.post(
            f"/ai-tasks/{analyze_body['id']}/retry?expected_attempt=0",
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
            self.add_setting(key, value)

        headers = self.auth_headers(include_client=True)
        for kind in ("transcribe", "analyze"):
            plan = self.client.post(
                "/task-batches/preview",
                headers=headers,
                json={"result_revision": self.result_revision(), "kind": kind, "audio_ids": [self.audio.id, self.audio.id, 999999]},
            ).json()
            assert plan["count"] == 1
            submitted = self.client.post(f"/task-batches/{plan['batch_id']}/submit", headers=headers)
            assert submitted.status_code == 200 and submitted.json()["created"] == 1
            assert len(submitted.json()["task_ids"]) == 1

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
        [[], [0], [-1]],
    )
    def test_batch_task_admission_rejects_invalid_request_sizes(self, audio_ids):
        response = self.client.post(
            "/task-batches/preview",
            headers=self.auth_headers(include_client=True),
            json={"result_revision": self.result_revision(), "kind": "transcribe", "audio_ids": audio_ids},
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
        queued = self.client.post(
            f"/audio-items/{self.audio.id}/transcribe",
            params=self.upload_params(audio_id=self.audio.id),
            headers=headers,
        ).json()
        with Session(self.engine) as session:
            from app.services.library_service import delete_library_root
            delete_library_root(session, self.library_root.id)
        called = []

        async def record(**kwargs):
            called.append(True)

        monkeypatch.setattr("app.provider_runtime.transcribe_external_audio", record)
        asyncio.run(tasks._worker_iteration())
        assert not called
        with Session(self.engine) as session:
            assert session.get(AITask, queued["id"]).error_code == "audio.outside_library"
        retry = self.client.post(f"/ai-tasks/{queued['id']}/retry?expected_attempt=0", headers=headers)
        assert retry.json()["detail"]["code"] == "audio.outside_library"
        plan = self.client.post(
            "/task-batches/preview",
            headers=headers,
            json={"result_revision": self.result_revision(), "kind": "transcribe", "audio_ids": [self.audio.id]},
        ).json()
        batch = self.client.post(f"/task-batches/{plan['batch_id']}/submit", headers=headers)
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

        english_prompt = task_handlers._build_analyze_prompt(context, "Hello", "en")
        chinese_prompt = task_handlers._build_analyze_prompt(context, "Hello", "zh-CN")
        automatic_prompt = task_handlers._build_analyze_prompt(context, "Hello", "auto")

        assert "Use English for description and tags" in english_prompt
        assert "description 和 tags 使用简体中文" in chinese_prompt
        assert "主要语言" in automatic_prompt
        assert '"language": "ISO 639-1 code"' in english_prompt

    def test_asr_unconfigured_and_no_installer(self):
        headers = self.auth_headers(include_client=True)
        self.add_setting("asr.provider", "faster_whisper")
        self.add_setting("asr.external.endpoint", "http://127.0.0.1:8000/v1")
        self.add_setting("asr.external.model_name", "unused")
        assert self.client.post(f"/audio-items/{self.audio.id}/transcribe", headers=headers).status_code == 400
        assert self.client.post("/asr/whisper-component/install", headers=headers).status_code == 404

    def test_probe_requires_opt_in_and_uses_synthetic_sample(self, monkeypatch):
        from pathlib import Path
        calls = []
        async def probe(path, endpoint, model, **kwargs):
            assert Path(path).name == "audux-tone.wav"
            assert Path(path).read_bytes().startswith(b"RIFF")
            calls.append(endpoint)
            return {"segments": []}
        monkeypatch.setattr("app.services.asr_probe_service.transcribe_external_audio", probe)
        self.add_setting("asr.provider", "external")
        self.add_setting("asr.external.model_name", "test")
        self.add_setting("asr.external.endpoint", "https://asr.example.test/v1")
        headers = self.auth_headers(include_client=True)
        assert self.client.post("/asr/probe", headers=self.auth_headers()).status_code == 403
        assert self.client.post("/asr/probe", headers=headers).status_code == 400
        assert not calls
        self.add_setting("asr.external.allow_remote_endpoint", "true")
        assert self.client.post("/asr/probe", headers=headers).json() == {"has_segments": False}
        assert len(calls) == 1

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
                media_version=completed_asr_audio.media_version, audio_id=completed_asr_audio.id,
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
            session.add(Transcript(media_version=audio.media_version, audio_id=audio.id, full_text="old result"))
            session.add(AITask(audio_id=audio.id, task_type="transcribe", status=status))
            session.commit()
        assert tasks.recover_interrupted_tasks() == 1
        with Session(self.engine) as session:
            assert session.exec(select(AITask.status)).one() == expected
            assert session.exec(select(Transcript.full_text)).one() == "old result"
            assert session.get(AudioItem, audio.id).transcript_status == expected
