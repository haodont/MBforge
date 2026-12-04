"""The models.dev provider/model catalog, cached locally.

``https://models.dev/api.json`` is a provider-keyed object that carries each
provider's OpenAI-compatible base URL and its models' limits/capabilities. The
workbench uses it only to fill the model form; a failed download never blocks a
manual profile. The raw file is ~6 MB, so the cache stores a trimmed snapshot and
the UI asks for one provider's models at a time.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from mbforge.foundation import paths
from mbforge.foundation.errors import ModelNotAvailableError
from mbforge.foundation.files import load_json, save_json
from mbforge.foundation.logger import get_logger

logger = get_logger(__name__)

CATALOG_URL = "https://models.dev/api.json"
CACHE_TTL_SECONDS = 24 * 60 * 60
COMPATIBLE_NPMS = frozenset({"@ai-sdk/openai", "@ai-sdk/openai-compatible"})
_CATALOG_LOCK = threading.RLock()


@dataclass(frozen=True)
class Catalog:
    providers: dict[str, dict[str, Any]]
    fetched_at: int
    stale: bool = False


def cache_path() -> Path:
    return paths.GLOBAL_APP_DIR / "cache" / "models-dev.json"


def load_catalog(*, refresh: bool = False) -> Catalog:
    """Return the trimmed catalog, downloading it when missing or stale."""
    with _CATALOG_LOCK:
        cached = _read_cache()
        if cached is not None and not refresh and _fresh(cached):
            return cached
        try:
            raw = _download()
            catalog = Catalog(
                providers=_trim(raw),
                fetched_at=int(time.time()),
            )
            _write_cache(catalog)
            return catalog
        except Exception as exc:
            if cached is not None:
                logger.warning("models.dev refresh failed, using stale cache: %s", exc)
                return Catalog(cached.providers, cached.fetched_at, stale=True)
            raise ModelNotAvailableError(
                "The models.dev catalog is unavailable.",
                detail=f"{CATALOG_URL}: {exc}",
            ) from exc


def _download() -> dict[str, Any]:
    with httpx.Client(
        timeout=httpx.Timeout(30.0, connect=10.0),
        follow_redirects=True,
        headers={"User-Agent": "MBForge/0.3 model-catalog"},
    ) as client:
        response = client.get(CATALOG_URL)
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, dict):
        msg = f"models.dev returned {type(payload).__name__}, expected an object"
        raise ValueError(msg)
    return payload


def _trim(raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
    providers: dict[str, dict[str, Any]] = {}
    for provider_id, raw_provider in raw.items():
        if not isinstance(raw_provider, dict):
            continue
        npm = str(raw_provider.get("npm") or "")
        models: list[dict[str, Any]] = []
        raw_models = raw_provider.get("models")
        if isinstance(raw_models, dict):
            for key, raw_model in raw_models.items():
                if not isinstance(raw_model, dict):
                    continue
                model_id = str(raw_model.get("id") or key)
                limit = raw_model.get("limit")
                if not isinstance(limit, dict):
                    limit = {}
                modalities = raw_model.get("modalities")
                models.append(
                    {
                        "id": model_id,
                        "name": str(raw_model.get("name") or model_id),
                        "family": str(raw_model.get("family") or ""),
                        "context_window": _positive_int(limit.get("context")),
                        "max_tokens": _positive_int(limit.get("output")),
                        "tool_call": bool(raw_model.get("tool_call", False)),
                        "reasoning": bool(raw_model.get("reasoning", False)),
                        "attachment": bool(raw_model.get("attachment", False)),
                        "release_date": str(raw_model.get("release_date") or ""),
                        "modalities": modalities
                        if isinstance(modalities, dict)
                        else {},
                    }
                )
        providers[str(provider_id)] = {
            "id": str(provider_id),
            "name": str(raw_provider.get("name") or provider_id),
            "api": str(raw_provider.get("api") or ""),
            "env": [str(item) for item in raw_provider.get("env") or []],
            "doc": str(raw_provider.get("doc") or ""),
            "npm": npm,
            "compatible": npm in COMPATIBLE_NPMS,
            "models": sorted(models, key=lambda model: model["name"].lower()),
        }
    return providers


def _positive_int(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _fresh(catalog: Catalog) -> bool:
    return time.time() - catalog.fetched_at < CACHE_TTL_SECONDS


def _read_cache() -> Catalog | None:
    data = load_json(cache_path())
    if not isinstance(data, dict):
        return None
    providers = data.get("providers")
    fetched_at = data.get("fetched_at")
    if not isinstance(providers, dict) or not isinstance(fetched_at, int):
        return None
    clean = {
        str(provider_id): provider
        for provider_id, provider in providers.items()
        if isinstance(provider, dict)
    }
    return Catalog(providers=clean, fetched_at=fetched_at)


def _write_cache(catalog: Catalog) -> None:
    save_json(
        cache_path(),
        {
            "fetched_at": catalog.fetched_at,
            "source": CATALOG_URL,
            "providers": catalog.providers,
        },
    )


__all__ = ["CATALOG_URL", "Catalog", "load_catalog"]
