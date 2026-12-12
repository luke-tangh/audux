import pytest

from app.services import ai_service
from tests.api_test_support import ApiIntegrationTest


class TestLLMModelDiscoveryApi(ApiIntegrationTest):
    def test_discovers_models_without_requiring_a_model_name(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ):
        async def fake_discover(session, payload):
            assert payload.endpoint == "http://127.0.0.1:1234/v1"
            assert payload.api_key == "test-key"
            assert payload.timeout == 20
            return {
                "models": ["model-a", "model-b"],
                "is_local_endpoint": True,
                "privacy_warning": None,
                "privacy_warning_code": None,
            }

        monkeypatch.setattr(ai_service, "discover_llm_models", fake_discover)

        response = self.client.post(
            "/ai/models",
            headers=self.auth_headers(include_client=True),
            json={
                "endpoint": "http://127.0.0.1:1234/v1",
                "api_key": "test-key",
                "timeout": 20,
            },
        )

        assert response.status_code == 200
        assert response.json()["models"] == ["model-a", "model-b"]

    @pytest.mark.parametrize("route", ["/ai/models", "/ai/test-llm"])
    def test_remote_probe_requires_permission_and_matching_endpoint(self, route, monkeypatch):
        calls = []

        async def unexpected_request(**kwargs):
            calls.append(kwargs["endpoint"])
            raise AssertionError("A disallowed endpoint must not be contacted")

        monkeypatch.setattr(ai_service, "list_openai_compatible_models", unexpected_request)
        monkeypatch.setattr(ai_service, "call_openai_compatible_chat", unexpected_request)
        endpoint = "https://models.example/v1"
        self.add_setting("llm.endpoint", endpoint)

        def probe(url):
            return self.client.post(
                route, headers=self.auth_headers(include_client=True),
                json={"endpoint": url, "model_name": "test"},
            )

        assert probe(endpoint).status_code == 400
        self.add_setting("llm.allow_remote_endpoint", "true")
        assert probe("https://other.example/v1").status_code == 400
        assert probe("https://models.example/other").status_code == 400
        assert probe("http://user@localhost/v1").status_code == 400
        assert calls == []

    def test_remote_discovery_uses_saved_provider(self, monkeypatch):
        endpoint = "https://models.example/v1"
        self.add_setting("llm.endpoint", endpoint)
        self.add_setting("llm.allow_remote_endpoint", "true")

        async def models(**kwargs):
            assert kwargs["endpoint"] == endpoint
            return ["example-model"]

        monkeypatch.setattr(ai_service, "list_openai_compatible_models", models)
        response = self.client.post(
            "/ai/models", headers=self.auth_headers(include_client=True),
            json={"endpoint": endpoint},
        )
        assert response.status_code == 200
        assert response.json()["models"] == ["example-model"]
        assert not response.json()["is_local_endpoint"]
