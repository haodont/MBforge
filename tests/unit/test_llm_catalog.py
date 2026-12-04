"""models.dev catalog trimming, cache fallback and the provider projections.

Network access is always replaced by a fixture; the contract is that a failed
refresh keeps the last cache and a manual profile never depends on this path.
"""

from __future__ import annotations

import pytest

from mbforge.foundation import paths
from mbforge.foundation.errors import ModelNotAvailableError
from mbforge.foundation.llm import catalog as catalog_module
from mbforge.service.use_cases.system import llm_catalog

_RAW = {
    "alpha": {
        "id": "alpha",
        "name": "Alpha Gateway",
        "api": "https://alpha.test/v1",
        "env": ["ALPHA_KEY"],
        "doc": "https://alpha.test/docs",
        "npm": "@ai-sdk/openai-compatible",
        "models": {
            "large": {
                "id": "alpha-large",
                "name": "Alpha Large",
                "family": "alpha",
                "limit": {"context": 200000, "output": 32000},
                "tool_call": True,
                "reasoning": True,
                "modalities": {"input": ["text"], "output": ["text"]},
            },
            "small": {
                "id": "small",
                "name": "Alpha Small",
                "limit": {"context": 16000, "output": 2048},
                "tool_call": False,
            },
        },
    },
    "beta": {
        "id": "beta",
        "name": "Beta Native",
        "api": "https://beta.test",
        "npm": "@ai-sdk/anthropic",
        "models": {"m": {"id": "m", "name": "M"}},
    },
}


@pytest.fixture
def isolated_catalog(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "GLOBAL_APP_DIR", tmp_path)
    monkeypatch.setattr(catalog_module, "_download", lambda: _RAW)
    yield


def test_catalog_trims_models_and_sorts_the_provider_list(isolated_catalog) -> None:
    providers = llm_catalog.list_providers()

    assert [provider.id for provider in providers.providers] == ["alpha", "beta"]
    alpha = providers.providers[0]
    assert alpha.api == "https://alpha.test/v1"
    assert alpha.compatible is True
    assert alpha.model_count == 2
    assert providers.source == catalog_module.CATALOG_URL
    assert (paths.GLOBAL_APP_DIR / "cache" / "models-dev.json").is_file()

    detail = llm_catalog.provider_detail("alpha")
    assert [model.id for model in detail.models] == ["alpha-large", "small"]
    large = detail.models[0]
    assert large.context_window == 200000
    assert large.max_tokens == 32000
    assert large.tool_call is True
    assert detail.provider.compatible is True

    beta = llm_catalog.provider_detail("beta")
    assert beta.provider.compatible is False
    assert beta.models[0].context_window is None


def test_failed_refresh_keeps_stale_cache(isolated_catalog, monkeypatch) -> None:
    fresh = llm_catalog.list_providers()
    assert fresh.stale is False

    def fail():
        raise OSError("offline")

    monkeypatch.setattr(catalog_module, "_download", fail)
    stale = llm_catalog.list_providers(refresh=True)
    assert stale.stale is True
    assert [provider.id for provider in stale.providers] == ["alpha", "beta"]


def test_missing_cache_and_network_raise_a_typed_error(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(paths, "GLOBAL_APP_DIR", tmp_path)
    monkeypatch.setattr(
        catalog_module,
        "_download",
        lambda: (_ for _ in ()).throw(OSError("offline")),
    )
    with pytest.raises(ModelNotAvailableError):
        llm_catalog.list_providers()
