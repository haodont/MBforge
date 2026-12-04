"""Saved model profiles for the web workbench.

The settings file is the store; this module validates a profile through the
same ``ProviderSettings`` the agent uses, keeps profile ids stable, and never
returns a stored API key. The API adapter decides whether a saved change can be
applied to the live agent immediately or must wait for the current turn.
"""

from __future__ import annotations

from uuid import uuid4

from mbforge.foundation.config import (
    AppConfig,
    LlmProfileConfig,
    load_global_config,
    profile_mapping,
    update_settings,
)
from mbforge.foundation.errors import ConflictError, NotFoundError, ValidationError
from mbforge.foundation.llm import ProviderSettings, probe_provider
from mbforge.service.dto.settings import (
    LlmProfileCreate,
    LlmProfileUpdate,
    LlmProfileView,
    LlmSettingsView,
    LlmTestRequest,
    LlmTestResult,
)

_SETTING_FIELDS = (
    "provider",
    "model",
    "base_url",
    "api_key",
    "temperature",
    "top_p",
    "max_tokens",
    "request_timeout",
    "context_window",
)


def _settings(raw: dict[str, object]) -> ProviderSettings:
    try:
        return ProviderSettings.from_mapping(raw)
    except Exception as exc:
        if isinstance(exc, ValidationError):
            raise
        raise ValidationError(
            str(exc), detail="Check the model name and base URL."
        ) from exc


def _view(config: AppConfig) -> LlmSettingsView:
    profiles = getattr(config, "llm_profiles", []) or []
    active_id = getattr(config, "llm_active_id", None)
    return LlmSettingsView(
        profiles=[
            LlmProfileView(
                id=profile.id,
                name=profile.name or profile.model or profile.id,
                provider=profile.provider,
                model=profile.model,
                base_url=profile.base_url,
                has_api_key=bool(profile.api_key),
                temperature=profile.temperature,
                top_p=profile.top_p,
                max_tokens=profile.max_tokens,
                request_timeout=profile.request_timeout,
                context_window=profile.context_window,
                active=profile.id == active_id,
            )
            for profile in profiles
        ],
        active_id=active_id,
    )


def list_llm_settings() -> LlmSettingsView:
    return _view(load_global_config())


def _profile_from_create(payload: LlmProfileCreate) -> LlmProfileConfig:
    raw = payload.model_dump()
    settings = _settings(raw)
    return LlmProfileConfig(
        id=uuid4().hex[:8],
        name=payload.name.strip() or settings.model,
        provider=settings.provider,
        model=settings.model,
        base_url=settings.base_url,
        api_key=settings.api_key,
        temperature=settings.temperature,
        top_p=settings.top_p,
        max_tokens=settings.max_tokens,
        request_timeout=settings.request_timeout,
        context_window=settings.context_window,
    )


def _save(profiles: list[LlmProfileConfig], active_id: str | None) -> LlmSettingsView:
    update_settings(
        {
            "llm_profiles": [profile.model_dump() for profile in profiles],
            "llm_active_id": active_id,
        }
    )
    return list_llm_settings()


def create_llm_profile(payload: LlmProfileCreate) -> LlmSettingsView:
    config = load_global_config()
    profile = _profile_from_create(payload)
    profiles = [*config.llm_profiles, profile]
    active_id = config.llm_active_id or profile.id
    return _save(profiles, active_id)


def _find(profile_id: str) -> tuple[AppConfig, LlmProfileConfig]:
    config = load_global_config()
    for profile in config.llm_profiles:
        if profile.id == profile_id:
            return config, profile
    raise NotFoundError(f"Model profile not found: {profile_id}")


def update_llm_profile(profile_id: str, payload: LlmProfileUpdate) -> LlmSettingsView:
    config, existing = _find(profile_id)
    incoming = payload.model_dump(exclude_unset=True)
    if incoming.get("api_key") is None:
        incoming.pop("api_key", None)
    raw = profile_mapping(existing)
    raw.update(incoming)
    settings = _settings(raw)
    name = payload.name.strip() if payload.name is not None else existing.name
    updated = existing.model_copy(
        update={
            "name": name or settings.model,
            "provider": settings.provider,
            "model": settings.model,
            "base_url": settings.base_url,
            "api_key": settings.api_key,
            "temperature": settings.temperature,
            "top_p": settings.top_p,
            "max_tokens": settings.max_tokens,
            "request_timeout": settings.request_timeout,
            "context_window": settings.context_window,
        }
    )
    profiles = [
        updated if profile.id == profile_id else profile
        for profile in config.llm_profiles
    ]
    return _save(profiles, config.llm_active_id)


def delete_llm_profile(profile_id: str) -> LlmSettingsView:
    config, _ = _find(profile_id)
    if len(config.llm_profiles) <= 1:
        raise ConflictError(
            "Keep at least one model profile; add another before deleting this one."
        )
    profiles = [profile for profile in config.llm_profiles if profile.id != profile_id]
    active_id = config.llm_active_id
    if active_id == profile_id:
        active_id = profiles[0].id
    return _save(profiles, active_id)


def activate_llm_profile(profile_id: str) -> LlmSettingsView:
    config, _ = _find(profile_id)
    return _save(list(config.llm_profiles), profile_id)


async def test_llm_profile(payload: LlmTestRequest) -> LlmTestResult:
    raw = payload.model_dump(exclude_none=True)
    if payload.profile_id:
        _, existing = _find(payload.profile_id)
        if payload.api_key is None or raw.get("api_key") == "***":
            raw["api_key"] = existing.api_key
        # A test request carries the form's values; only the key is reused.
        raw.setdefault("provider", existing.provider)
    settings = _settings(raw)
    result = await probe_provider(settings)
    return LlmTestResult(
        ok=result.ok,
        latency_ms=result.latency_ms,
        message=result.message,
    )
