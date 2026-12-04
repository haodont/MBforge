"""Model profile CRUD, key redaction and the agent-facing resolution.

The settings file is the store; these tests isolate it to ``tmp_path`` and use a
stubbed probe for the one network-shaped operation.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from mbforge.foundation import config
from mbforge.foundation.errors import ConflictError
from mbforge.foundation.llm import ProbeResult
from mbforge.service.dto.settings import (
    LlmProfileCreate,
    LlmProfileUpdate,
    LlmTestRequest,
)
from mbforge.service.use_cases.system import llm_settings


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch, tmp_path: Path):
    settings_path = tmp_path / "settings.json"
    monkeypatch.setattr(config, "_SETTINGS_PATH", settings_path)
    monkeypatch.setattr(config, "GLOBAL_APP_DIR", tmp_path)
    config.reset_config_cache()
    settings_path.write_text(
        json.dumps({"library_root": str(tmp_path)}), encoding="utf-8"
    )
    yield
    config.reset_config_cache()


def _create(**overrides):
    values = {
        "name": "Test model",
        "model": "model-a",
        "base_url": "https://example.test/v1",
        "api_key": "secret-key",
    }
    values.update(overrides)
    return llm_settings.create_llm_profile(LlmProfileCreate(**values))


def test_create_shows_a_masked_key_and_update_keeps_or_clears_it() -> None:
    created = _create()
    profile = created.profiles[0]
    assert created.active_id == profile.id
    assert profile.active is True
    assert profile.has_api_key is True
    assert "api_key" not in profile.model_dump()

    kept = llm_settings.update_llm_profile(
        profile.id, LlmProfileUpdate(name="Renamed", model="model-b")
    )
    kept_profile = kept.profiles[0]
    assert kept_profile.name == "Renamed"
    assert kept_profile.model == "model-b"
    assert kept_profile.has_api_key is True

    cleared = llm_settings.update_llm_profile(profile.id, LlmProfileUpdate(api_key=""))
    assert cleared.profiles[0].has_api_key is False
    stored = json.loads(config._SETTINGS_PATH.read_text(encoding="utf-8"))
    assert stored["llm"]["api_key"] == ""
    assert stored["llm_profiles"][0]["api_key"] == ""


def test_activate_and_delete_keep_one_valid_profile() -> None:
    first = _create(name="First", model="model-a").profiles[0]
    second_view = _create(name="Second", model="model-b")
    second = next(
        profile for profile in second_view.profiles if profile.name == "Second"
    )

    active = llm_settings.activate_llm_profile(second.id)
    assert active.active_id == second.id
    assert active.profiles[1].active is True

    after_delete = llm_settings.delete_llm_profile(first.id)
    assert [profile.id for profile in after_delete.profiles] == [second.id]
    assert after_delete.active_id == second.id

    with pytest.raises(ConflictError):
        llm_settings.delete_llm_profile(second.id)


def test_test_profile_reuses_the_stored_key(monkeypatch) -> None:
    created = _create()
    captured: dict[str, object] = {}

    async def fake_probe(settings):
        captured["api_key"] = settings.api_key
        captured["model"] = settings.model
        return ProbeResult(ok=True, latency_ms=12, message="ok")

    monkeypatch.setattr(llm_settings, "probe_provider", fake_probe)
    result = asyncio.run(
        llm_settings.test_llm_profile(
            LlmTestRequest(
                profile_id=created.profiles[0].id,
                model="model-c",
                base_url="https://example.test/v1",
                api_key=None,
            )
        )
    )
    assert result.ok is True
    assert captured == {"api_key": "secret-key", "model": "model-c"}


def test_the_http_surface_returns_profiles_without_the_key(monkeypatch) -> None:
    """The browser route is the same service and never serializes a secret."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from mbforge.api.http.system import settings as settings_router

    class FakeAgent:
        async def apply_settings(self) -> str:
            return "applied"

    app = FastAPI()
    app.state.agent_session = FakeAgent()
    app.include_router(
        settings_router.router, prefix="/api/v1/settings", tags=["settings"]
    )
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/settings/llm/profiles",
            json={
                "name": "HTTP model",
                "model": "model-a",
                "base_url": "https://example.test/v1",
                "api_key": "http-secret",
            },
        )
        assert created.status_code == 200
        payload = created.json()
        profile = payload["profiles"][0]
        assert profile["has_api_key"] is True
        assert "api_key" not in profile
        assert payload["agent_reload"] == "applied"
        assert "http-secret" not in created.text

        listed = client.get("/api/v1/settings/llm")
        assert listed.status_code == 200
        assert listed.json()["profiles"][0]["id"] == profile["id"]


def test_catalog_routes_are_served_without_touching_the_network(monkeypatch) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from mbforge.api.http.system import settings as settings_router
    from mbforge.service.dto.settings import (
        CatalogModel,
        CatalogProvider,
        CatalogProviderDetail,
        CatalogProviderList,
    )

    provider = CatalogProvider(
        id="alpha",
        name="Alpha",
        api="https://alpha.test/v1",
        compatible=True,
        model_count=1,
    )
    listed = CatalogProviderList(
        providers=[provider], fetched_at=1, source="https://models.dev/api.json"
    )
    detail = CatalogProviderDetail(
        provider=provider,
        models=[CatalogModel(id="m", name="M", tool_call=True)],
        fetched_at=1,
        source="https://models.dev/api.json",
    )
    monkeypatch.setattr(
        settings_router.llm_catalog,
        "list_providers",
        lambda refresh=False: listed,
    )
    monkeypatch.setattr(
        settings_router.llm_catalog,
        "provider_detail",
        lambda provider_id, refresh=False: detail,
    )

    app = FastAPI()
    app.include_router(
        settings_router.router, prefix="/api/v1/settings", tags=["settings"]
    )
    with TestClient(app) as client:
        assert (
            client.get("/api/v1/settings/llm/catalog").json()["providers"][0]["id"]
            == "alpha"
        )
        assert client.post("/api/v1/settings/llm/catalog/refresh").status_code == 200
        response = client.get("/api/v1/settings/llm/catalog/alpha")
        assert response.status_code == 200
        assert response.json()["models"][0]["id"] == "m"
