import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from sqlmodel import Session

from tests.api_test_support import ApiIntegrationTest
from app.browser_lite import BrowserLiteApplication
from app.lite_instance import INSTANCE_HEADER, LiteInstance, lite_instance
from app.models import ScanTask
from app.services import lite_picker, lite_updates
import run_browser_lite


def test_instance_lock_reuses_only_the_verified_loopback_server(tmp_path, monkeypatch):
    with lite_instance(tmp_path) as owner:
        assert isinstance(owner, LiteInstance)
        owner.publish(49010)
        probe = Mock(return_value=httpx.Response(200, headers={INSTANCE_HEADER: "unrelated"}))
        monkeypatch.setattr(httpx.Client, "get", probe)
        with pytest.raises(RuntimeError, match="busy"):
            with lite_instance(tmp_path, timeout=0):
                pytest.fail("an unrelated HTTP service must not be reused")
        probe.assert_called_once_with("http://127.0.0.1:49010/health", timeout=0.5)
        probe.return_value = httpx.Response(200, headers={INSTANCE_HEADER: owner.identifier})
        with lite_instance(tmp_path) as duplicate:
            assert duplicate == "http://127.0.0.1:49010"
        with lite_instance(tmp_path / "other") as separate:
            assert isinstance(separate, LiteInstance)

    # A new owner ignores stale metadata, even if that port is still serving HTTP.
    (tmp_path / "browser-lite.lock").write_text(f" 49010 {owner.identifier}\n")
    with lite_instance(tmp_path) as restarted:
        assert isinstance(restarted, LiteInstance)
        assert restarted.identifier != owner.identifier


def test_stop_never_launches_a_server_or_browser(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("app.db.APP_DATA_DIR", tmp_path)
    monkeypatch.setenv("AUDUX_BROWSER_PORT", "invalid")
    monkeypatch.setattr(run_browser_lite, "_serve", lambda *_: pytest.fail("launched"))
    run_browser_lite.main(["--stop"])
    assert "not running" in capsys.readouterr().out
    for option in ["--mcp", "--no-browser"]:
        with pytest.raises(SystemExit) as error:
            run_browser_lite.main(["--stop", option])
        assert error.value.code == 2


class TestLiteLifecycle(ApiIntegrationTest):
    @pytest.fixture(autouse=True)
    def lite(self, api_test_context, tmp_path: Path):
        (tmp_path / "index.html").write_text("test")
        self.stop = AsyncMock()
        self.lite_app = BrowserLiteApplication(tmp_path, instance_id="lite-test", shutdown=self.stop)

    def request(self, method: str, path: str, **kwargs):
        kwargs.setdefault("headers", self.auth_headers(include_client=True))

        async def send():
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.lite_app), base_url="http://127.0.0.1:9123"
            ) as client:
                return await client.request(method, path, **kwargs)

        return asyncio.run(send())

    def test_only_the_local_lite_client_can_request_shutdown(self):
        assert self.request("GET", "/health").headers[INSTANCE_HEADER] == "lite-test"
        headers = self.auth_headers(include_client=True)
        assert self.client.post("/lite/shutdown", headers=headers).status_code == 404
        assert self.request("POST", "/lite/shutdown", headers=self.auth_headers()).status_code == 403
        assert self.request("POST", "/lite/shutdown", headers={"X-Audux-Client": "audux"}).status_code == 401
        for origin in ["https://tauri.localhost", "http://127.0.0.1:9124"]:
            assert self.request("POST", "/lite/shutdown", headers={**headers, "Origin": origin}).status_code == 403
        assert self.request("POST", "/lite/shutdown?check_only=true").status_code == 200
        self.stop.assert_not_called()
        result = self.request("POST", "/lite/shutdown", headers={**headers, "Origin": "http://127.0.0.1:9123"})
        assert result.json() == {"ok": True}
        self.stop.assert_awaited_once_with()

    def test_shutdown_refuses_active_scan(self):
        root = self.add_library_root(self.root_path / "music")
        with Session(self.engine) as session:
            session.add(ScanTask(root_id=root.id, status="running"))
            session.commit()
        result = self.request("POST", "/lite/shutdown")
        assert result.status_code == 409
        assert result.json()["detail"]["code"] == "lite.active_tasks"
        self.stop.assert_not_called()

    @pytest.mark.parametrize("path", ["/lite/picker/folder", "/lite/updates/check"])
    def test_native_dialogs_and_release_check_require_local_lite_client(self, path, monkeypatch):
        picker = AsyncMock()
        checker = Mock()
        monkeypatch.setattr(lite_picker, "pick_path", picker)
        monkeypatch.setattr(lite_updates, "check_for_update", checker)
        headers = self.auth_headers(include_client=True)
        assert self.client.post(path, headers=headers).status_code == 404
        assert self.request("POST", path, headers=self.auth_headers()).status_code == 403
        assert self.request("POST", path, headers={"X-Audux-Client": "audux"}).status_code == 401
        origin = {**headers, "Origin": "https://tauri.localhost"}
        assert self.request("POST", path, headers=origin).status_code == 403
        picker.assert_not_called()
        checker.assert_not_called()

    def test_picker_only_accepts_audio_and_folder_and_does_not_import(self, monkeypatch):
        monkeypatch.setattr(lite_picker, "picker_available", lambda: True)
        picker = AsyncMock(side_effect=["/music", None])
        monkeypatch.setattr(lite_picker, "pick_path", picker)
        assert self.request("GET", "/lite/picker").json() == {"available": True}
        assert self.request("POST", "/lite/picker/other").status_code == 422
        assert self.request("POST", "/lite/picker/folder").json() == {"path": "/music"}
        assert self.request("POST", "/lite/picker/audio").json() == {"path": None}
        assert self.request("GET", "/library-roots").json() == []

    def test_only_one_picker_can_run_and_shutdown_waits_for_it(self, monkeypatch):
        monkeypatch.setattr(lite_picker, "_picker_command", lambda kind: (["dialog"], None))
        with lite_picker._PICKER_LOCK:
            for path in ["/lite/picker/folder", "/lite/shutdown"]:
                result = self.request("POST", path)
                assert result.status_code == 409
                assert result.json()["detail"]["code"] == "lite.picker_busy"
        self.stop.assert_not_called()

    def test_disconnecting_through_api_middleware_closes_native_dialog(self, monkeypatch):
        async def wait_for_exit(_):
            await asyncio.Event().wait()

        child = Mock(returncode=None, communicate=wait_for_exit, wait=AsyncMock())
        monkeypatch.setattr(lite_picker, "_picker_command", lambda kind: (["dialog"], None))
        monkeypatch.setattr(lite_picker.asyncio, "create_subprocess_exec", AsyncMock(return_value=child))
        monkeypatch.setattr(lite_picker, "_TIMEOUT", 1)
        headers = self.auth_headers(include_client=True)
        scope = {
            "type": "http", "method": "POST", "scheme": "http", "path": "/lite/picker/folder",
            "server": ("127.0.0.1", 9123), "query_string": b"",
            "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        }
        events = iter([{"type": "http.request", "body": b""}, {"type": "http.disconnect"}])

        async def receive():
            await asyncio.sleep(0)
            return next(events)

        send = AsyncMock()
        asyncio.run(self.lite_app(scope, receive, send))
        child.kill.assert_called_once()
        child.wait.assert_awaited_once()
        assert send.await_args_list[0].args[0]["status"] == 200
        assert not lite_picker.picker_busy()

    def test_preferences_are_scoped_and_partial_changes_preserve_other_keys(self):
        self.add_setting("llm.api_key", "private")
        self.add_setting("ui.lite.audux-theme", "invalid")
        path = "/lite/preferences"
        assert self.request("GET", path).json() == {}
        values = {
            "audux-theme": "light",
            "audux-language": "zh-CN",
            "audux-list-density": "compact",
            "audux.sidebar.collapsed": "true",
            "volume": "0.25",
            "playbackRate": "1.5",
            "audux.activity-center.position.v1": '{"x":12,"y":50}',
            "audux-playback-session": '{"version":2,"media_versions":["a","b","a"],"audio_ids":[1,2,1],"current_audio_id":1,"current_index":2}',
        }
        assert self.request("PATCH", path, json=values).status_code == 200
        assert self.request("GET", path).json() == values
        patch = {"volume": "0", "audux-playback-session": None}
        assert self.request("PATCH", path, json=patch).status_code == 200
        del values["audux-playback-session"]
        assert self.request("GET", path).json() == {**values, "volume": "0"}

    @pytest.mark.parametrize("invalid", [
        {"llm.api_key": "not-a-preference"},
        {"audux-language": "unknown"},
        {"volume": "NaN"},
        {"playbackRate": "10"},
        {"audux.activity-center.position.v1": '{"x":1,"y":Infinity}'},
        {"audux-playback-session": '{"version":1,"audio_ids":[-1],"current_audio_id":null}'},
        {"audux-playback-session": '{"version":2,"media_versions":["a","b"],"audio_ids":[1,2],"current_audio_id":1,"current_index":1}'},
        {"audux-playback-session": '{"version":2,"media_versions":["a"],"audio_ids":[1],"current_audio_id":1,"current_index":1}'},
    ])
    def test_invalid_patch_is_atomic(self, invalid):
        path = "/lite/preferences"
        assert self.request("PATCH", path, json={"audux-theme": "dark", **invalid}).status_code == 422
        assert self.request("GET", path).json() == {}
