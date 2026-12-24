import asyncio
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import event
from sqlmodel import Session, create_engine


from app import db, local_security
from app.db import get_session
from app.main import app
from app.models import AudioItem, LibraryRoot, Setting


class AsgiTestClient:
    def request(self, method: str, url: str, **kwargs) -> httpx.Response:
        async def send() -> httpx.Response:
            transport = httpx.ASGITransport(app=app)

            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                return await client.request(method, url, **kwargs)

        return asyncio.run(send())

    def get(self, url: str, **kwargs) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs) -> httpx.Response:
        return self.request("POST", url, **kwargs)

    def put(self, url: str, **kwargs) -> httpx.Response:
        return self.request("PUT", url, **kwargs)

    def close(self):
        return None


# FastAPI forwards a keyword named "function" to the callable.
async def run_sync_endpoint_inline(function, /, *args, **kwargs):
    return function(*args, **kwargs)


class ApiIntegrationTest:
    @pytest.fixture(autouse=True)
    def api_test_context(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> Iterator[None]:
        self.root_path = tmp_path
        self.db_path = self.root_path / "test.sqlite"
        self.engine = create_engine(
            f"sqlite:///{self.db_path}",
            connect_args={
                "check_same_thread": False,
                "timeout": 30,
            },
        )

        @event.listens_for(self.engine, "connect")
        def set_sqlite_pragma(dbapi_connection, connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.close()

        try:
            monkeypatch.setattr(db, "DB_PATH", self.db_path)
            monkeypatch.setattr(db, "engine", self.engine)
            db.create_db_and_tables()

            async def get_test_session():
                with Session(self.engine) as session:
                    yield session

            app.dependency_overrides[get_session] = get_test_session
            monkeypatch.setattr(
                local_security,
                "AUDUX_TOKEN_FILE",
                self.root_path / "local_api_token",
            )

            # The test transport already owns an event loop. Running synchronous
            # endpoints inline avoids an extra worker thread without changing route,
            # middleware, dependency or transaction behavior under test.
            monkeypatch.setattr(
                "fastapi.routing.run_in_threadpool",
                run_sync_endpoint_inline,
            )

            self.client = AsgiTestClient()
            token_response = self.client.get(
                "/auth/token",
                headers={
                    local_security.AUDUX_CLIENT_HEADER_NAME:
                        local_security.AUDUX_CLIENT_HEADER_VALUE,
                },
            )
            if token_response.status_code != 200:
                raise AssertionError(token_response.text)

            self.token = token_response.json()["token"]
            yield
        finally:
            if hasattr(self, "client"):
                self.client.close()
            app.dependency_overrides.pop(get_session, None)
            self.engine.dispose()

    def auth_headers(
        self,
        *,
        include_client: bool = False,
        origin: str | None = None,
    ) -> dict[str, str]:
        headers = {
            local_security.AUDUX_TOKEN_HEADER_NAME: self.token,
        }

        if include_client:
            headers[local_security.AUDUX_CLIENT_HEADER_NAME] = (
                local_security.AUDUX_CLIENT_HEADER_VALUE
            )

        if origin:
            headers["Origin"] = origin

        return headers

    def add_library_root(self, path: Path, *, enabled: bool = True) -> LibraryRoot:
        path.mkdir(parents=True, exist_ok=True)

        with Session(self.engine) as session:
            root = LibraryRoot(
                path=str(path.resolve()),
                is_enabled=enabled,
            )
            session.add(root)
            session.commit()
            session.refresh(root)
            return root

    def add_audio(
        self,
        path: Path,
        *,
        root_id: int | None,
        transcript_status: str = "none",
        ai_status: str = "none",
    ) -> AudioItem:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(b"test-audio-content")

        with Session(self.engine) as session:
            audio = AudioItem(
                file_path=str(path.resolve()),
                file_name=path.name,
                file_ext=path.suffix.lower(),
                file_size=path.stat().st_size,
                library_root_id=root_id,
                transcript_status=transcript_status,
                ai_status=ai_status,
            )
            session.add(audio)
            session.commit()
            session.refresh(audio)
            return audio

    def add_setting(self, key: str, value: str) -> Setting:
        with Session(self.engine) as session:
            setting = Setting(key=key, value=value)
            session.add(setting)
            session.commit()
            session.refresh(setting)
            return setting

    def transcript_target(self, audio_id: int) -> dict:
        from app.modules.transcript.revisions import _current_transcript

        with Session(self.engine) as session:
            current = _current_transcript(session, audio_id)
            return {
                "media_version": session.get(AudioItem, audio_id).media_version,
                "expected_revision_id": current.id if current else None,
            }

    def result_revision(self, **filters) -> str:
        from app.services.audio_query import build_audio_items_stmt, result_identity

        with Session(self.engine) as session:
            return result_identity(session, build_audio_items_stmt(session, **filters), filters)[1]

    def review_params(self, run_id=None, *, proposal_id=None):
        from app.models import OrganizationProposal
        from app.services.organization_run_service import review_revision

        with Session(self.engine) as session:
            if proposal_id is not None:
                run_id = session.get(OrganizationProposal, proposal_id).run_id
            return {"expected_review_revision": review_revision(session, run_id)}

    def conversation_params(self, scope: dict) -> dict:
        response = self.client.post("/agent/scope-preview", json=scope, headers=self.auth_headers(include_client=True))
        assert response.status_code == 200
        return {"scope": scope, "expected_scope_revision": response.json()["scope_revision"]}

    def deletion_params(self, path: str) -> dict:
        preview = self.client.get(f"{path}/deletion-preview", headers=self.auth_headers()).json()
        result = {"expected_revision": preview["revision"]}
        if "expected_revision_id" in preview:
            result["expected_revision_id"] = preview["expected_revision_id"]
        if "media_version" in preview:
            result["media_version"] = preview["media_version"]
        return result

    def media_params(self, audio_id: int) -> dict:
        with Session(self.engine) as session:
            return {"media_version": session.get(AudioItem, audio_id).media_version}

    def cover_params(self, audio_id: int) -> dict:
        from app.modules.library.media import cover_revision
        with Session(self.engine) as session:
            item = session.get(AudioItem, audio_id)
            return {"media_version": item.media_version, "expected_cover_revision": cover_revision(item.cover_path)}

    def location_params(self, audio_id: int) -> dict:
        with Session(self.engine) as session:
            item = session.get(AudioItem, audio_id)
            return {"media_version": item.media_version, "expected_file_path": item.file_path}

    def upload_params(self, **params):
        if "audio_id" in params:
            params.update(self.media_params(params["audio_id"]))
        preview = self.client.post("/asr/preview", headers=self.auth_headers(include_client=True), json=params)
        assert preview.status_code == 200
        return {"fingerprint": preview.json()["fingerprint"]}

    def put_setting(self, key: str, value: str):
        return self.client.put(
            "/settings",
            headers=self.auth_headers(include_client=True),
            json={
                "key": key,
                "value": value,
            },
        )


def confirmed_organization(session, payload):
    from app.services import organization_run_service as runs

    return payload.model_copy(update={"preview_fingerprint": runs.preview_run(session, payload)["fingerprint"]})


def confirmed_conversation(session, scope=None):
    from app.schemas import AgentConversationCreate, AgentScope
    from app.services.agent_service import preview_scope
    scope = scope or AgentScope()
    return AgentConversationCreate(scope=scope, expected_scope_revision=preview_scope(session, scope)["scope_revision"])
