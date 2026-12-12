import httpx
import pytest

from app.services import lite_updates
from app.services.errors import ServiceError


ARCHIVE = "audux-lite-x86_64-unknown-linux-gnu.zip"


def _release(monkeypatch, tag, assets=(ARCHIVE, "SHA256SUMS"), **fields):
    monkeypatch.setattr(lite_updates, "APP_VERSION", "1.9.1")
    monkeypatch.setattr(lite_updates, "target_triple", lambda: "x86_64-unknown-linux-gnu")
    monkeypatch.setattr(lite_updates, "_read_release", lambda: {
        "tag_name": tag, "assets": [{"name": name} for name in assets], **fields,
    })


@pytest.mark.parametrize("tag, newer", [("v1.10.0", True), ("v1.9.1", False), ("v1.9.0", False)])
def test_only_newer_stable_releases_are_offered(monkeypatch, tag, newer):
    _release(monkeypatch, tag, html_url="https://example.invalid/untrusted")
    assert lite_updates.check_for_update() == {
        "current_version": "1.9.1", "latest_version": tag[1:],
        "available": newer, "archive_name": ARCHIVE,
    }


@pytest.mark.parametrize("assets", [(ARCHIVE,), ("SHA256SUMS", "audux-lite-other.zip")])
def test_missing_platform_archive_or_checksums(monkeypatch, assets):
    _release(monkeypatch, "v1.9.2", assets=assets)
    assert lite_updates.check_for_update()["archive_name"] is None


@pytest.mark.parametrize("tag, flags", [
    ("v1.9.2", {"draft": True}),
    ("v1.9.2", {"prerelease": True}),
    ("v1.9.2-rc.1", {}),
    ("v1.2.3/evil", {}),
    (None, {}),
])
def test_malformed_or_non_stable_release_is_an_error(monkeypatch, tag, flags):
    _release(monkeypatch, tag, **flags)
    with pytest.raises(ServiceError) as error:
        lite_updates.check_for_update()
    assert error.value.code == "lite.update_check_failed"


@pytest.mark.parametrize("mode", ["ok", "timeout", "too_large", "redirect"])
def test_release_query_is_bounded_and_does_not_forward_local_credentials(monkeypatch, mode):
    calls = []
    def respond(request):
        calls.append(request)
        if mode == "timeout":
            raise httpx.ReadTimeout("offline")
        if mode == "too_large":
            return httpx.Response(200, content=b"x" * (lite_updates.MAX_RELEASE_BYTES + 1))
        if mode == "redirect":
            return httpx.Response(302, headers={"location": "https://example.invalid/"})
        return httpx.Response(200, json={"tag_name": "v1.0.1", "assets": []})

    actual_client = httpx.Client
    monkeypatch.setattr(
        lite_updates.httpx, "Client",
        lambda **kw: actual_client(transport=httpx.MockTransport(respond), **kw),
    )
    if mode == "ok":
        assert lite_updates.check_for_update()["latest_version"] == "1.0.1"
    else:
        with pytest.raises(ServiceError) as error:
            lite_updates.check_for_update()
        assert error.value.status_code == 502
    assert len(calls) == 1
    request = calls[0]
    assert request.method == "GET" and str(request.url) == lite_updates.LATEST_RELEASE
    assert not request.content
    assert not {"x-audux-token", "authorization", "cookie"}.intersection(request.headers)
