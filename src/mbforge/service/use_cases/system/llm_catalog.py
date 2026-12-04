"""Read-only projections of the models.dev catalog for the Settings page."""

from __future__ import annotations

from mbforge.foundation.errors import NotFoundError
from mbforge.foundation.llm.catalog import CATALOG_URL, load_catalog
from mbforge.service.dto.settings import (
    CatalogModel,
    CatalogProvider,
    CatalogProviderDetail,
    CatalogProviderList,
)


def list_providers(*, refresh: bool = False) -> CatalogProviderList:
    catalog = load_catalog(refresh=refresh)
    rows = [
        _provider(provider)
        for provider in sorted(
            catalog.providers.values(), key=lambda item: item["name"].lower()
        )
    ]
    return CatalogProviderList(
        providers=rows,
        fetched_at=catalog.fetched_at,
        stale=catalog.stale,
        source=CATALOG_URL,
    )


def provider_detail(
    provider_id: str, *, refresh: bool = False
) -> CatalogProviderDetail:
    catalog = load_catalog(refresh=refresh)
    raw = catalog.providers.get(provider_id)
    if raw is None:
        raise NotFoundError(f"models.dev provider not found: {provider_id}")
    provider = _provider(raw)
    models = sorted(
        (_model(model) for model in raw.get("models") or []),
        key=lambda model: model.name.lower(),
    )
    return CatalogProviderDetail(
        provider=provider,
        models=models,
        fetched_at=catalog.fetched_at,
        stale=catalog.stale,
        source=CATALOG_URL,
    )


def _provider(raw: dict[str, object]) -> CatalogProvider:
    models = raw.get("models")
    return CatalogProvider(
        id=str(raw.get("id") or ""),
        name=str(raw.get("name") or raw.get("id") or ""),
        api=str(raw.get("api") or ""),
        env=[str(item) for item in raw.get("env") or []],
        doc=str(raw.get("doc") or ""),
        compatible=bool(raw.get("compatible")),
        model_count=len(models) if isinstance(models, list) else 0,
    )


def _model(raw: object) -> CatalogModel:
    if not isinstance(raw, dict):
        return CatalogModel(id="", name="")
    return CatalogModel(
        id=str(raw.get("id") or ""),
        name=str(raw.get("name") or raw.get("id") or ""),
        family=str(raw.get("family") or ""),
        context_window=_optional_int(raw.get("context_window")),
        max_tokens=_optional_int(raw.get("max_tokens")),
        tool_call=bool(raw.get("tool_call")),
        reasoning=bool(raw.get("reasoning")),
        attachment=bool(raw.get("attachment")),
        release_date=str(raw.get("release_date") or ""),
        modalities=raw.get("modalities")
        if isinstance(raw.get("modalities"), dict)
        else {},
    )


def _optional_int(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


__all__ = ["list_providers", "provider_detail"]
