"""PydanticAI model construction for the workbench's one endpoint.

PydanticAI is the agent runtime: it owns Chat Completions transport, tool
calling, retries, streaming and message history. This module is the only place
the endpoint settings turn into a model object.
"""

from __future__ import annotations

from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings

from .config import ProviderSettings


def build_model(settings: ProviderSettings) -> OpenAIChatModel:
    """An OpenAI-compatible Chat Completions model for the configured endpoint."""
    provider = OpenAIProvider(
        base_url=settings.base_url,
        api_key=settings.api_key or "not-needed",
    )
    return OpenAIChatModel(settings.model, provider=provider)


def build_model_settings(settings: ProviderSettings) -> ModelSettings:
    values: ModelSettings = {
        "temperature": settings.temperature,
        "top_p": settings.top_p,
        "request_timeout": settings.request_timeout,
    }
    if settings.max_tokens:
        values["max_tokens"] = settings.max_tokens
    return values


__all__ = ["build_model", "build_model_settings"]
