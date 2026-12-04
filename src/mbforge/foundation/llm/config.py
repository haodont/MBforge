"""One configured chat endpoint, read from the active ``AppConfig.llm_profiles``
entry (falling back to the legacy ``AppConfig.llm`` mapping).

PydanticAI owns the provider transport. This module only normalises the values
the workbench stores (model, key, base URL) and builds the OpenAI-compatible
model object; there is no provider table and no vendor-specific branching.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from mbforge.foundation.config import (
    AppConfig,
    active_llm_profile,
    profile_mapping,
)
from mbforge.foundation.errors import ValidationError

#: Operation suffixes that may already be part of a pasted base URL.
_OPERATION_SUFFIXES = ("/chat/completions", "/completions", "/responses")


def _strip_operation_suffix(url: str) -> str:
    """Turn a pasted operation URL back into the base it belongs to."""
    parts = urlsplit(url.strip())
    path = parts.path.rstrip("/")
    lowered = path.lower()
    for suffix in _OPERATION_SUFFIXES:
        if lowered.endswith(suffix):
            path = path[: -len(suffix)].rstrip("/")
            break
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


@dataclass(frozen=True)
class ProviderSettings:
    """Validated provider values for one agent process."""

    provider: str
    model: str
    base_url: str
    api_key: str
    temperature: float = 0.7
    top_p: float = 1.0
    max_tokens: int | None = None
    request_timeout: float = 60.0
    context_window: int = 128_000

    @classmethod
    def from_app_config(cls, config: AppConfig) -> ProviderSettings:
        profile = active_llm_profile(config)
        raw = profile_mapping(profile) if profile is not None else (config.llm or {})
        return cls.from_mapping(raw)

    @classmethod
    def from_mapping(cls, raw: dict[str, Any]) -> ProviderSettings:
        model = str(raw.get("model") or "").strip()
        base_url = str(raw.get("base_url") or "").strip()
        if not model:
            raise ValidationError(
                "settings.llm.model is not configured",
                detail=(
                    "Add a model in the workbench's Settings page, or set "
                    "llm_profiles/model in library/settings.json."
                ),
            )
        if not base_url:
            raise ValidationError(
                "settings.llm.base_url is not configured",
                detail=(
                    "Set llm.base_url to an OpenAI-compatible endpoint such as "
                    "https://api.openai.com/v1."
                ),
            )
        parts = urlsplit(base_url)
        if parts.scheme not in ("http", "https"):
            raise ValidationError(
                "settings.llm.base_url must start with http:// or https://",
                detail=base_url,
            )
        if parts.query or parts.fragment:
            raise ValidationError(
                "settings.llm.base_url must not contain a query or fragment",
                detail=base_url,
            )
        return cls(
            provider=str(raw.get("provider") or "openai_compatible"),
            model=model,
            base_url=_strip_operation_suffix(base_url),
            api_key=str(raw.get("api_key") or "").strip(),
            temperature=_number(raw.get("temperature"), 0.7),
            top_p=_number(raw.get("top_p"), 1.0),
            max_tokens=_optional_positive_int(raw.get("max_tokens")),
            request_timeout=_number(raw.get("request_timeout"), 60.0),
            context_window=_optional_positive_int(raw.get("context_window")) or 128_000,
        )


def resolve_provider_settings(
    config: AppConfig,
    *,
    environ: dict[str, str] | None = None,
) -> ProviderSettings:
    """Resolve the active endpoint; environment variables are test-only overrides."""
    import os

    env = environ if environ is not None else dict(os.environ)
    profile = active_llm_profile(config)
    raw = profile_mapping(profile) if profile is not None else dict(config.llm or {})
    if any(env.get(name) for name in ("MBFORGE_LLM_BASE_URL", "MBFORGE_LLM_MODEL")):
        raw.update(
            {
                "base_url": env.get("MBFORGE_LLM_BASE_URL") or raw.get("base_url"),
                "model": env.get("MBFORGE_LLM_MODEL") or raw.get("model"),
                "api_key": env.get("MBFORGE_LLM_API_KEY") or raw.get("api_key"),
            }
        )
    return ProviderSettings.from_mapping(raw)


def _number(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _optional_positive_int(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


__all__ = [
    "ProviderSettings",
    "resolve_provider_settings",
]
