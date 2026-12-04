"""Model settings for the web workbench.

This is the one browser-owned write surface: a human adds, edits, tests or
selects an OpenAI-compatible chat endpoint. Library writes stay behind the
capability token; a saved profile only changes how the agent talks to a model.
The list and each mutation never return a stored API key.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request

from mbforge.foundation.logger import get_logger
from mbforge.service.dto.settings import (
    CatalogProviderDetail,
    CatalogProviderList,
    LlmProfileCreate,
    LlmProfileUpdate,
    LlmSettingsView,
    LlmTestRequest,
    LlmTestResult,
)
from mbforge.service.use_cases.system import llm_catalog, llm_settings

logger = get_logger(__name__)
router = APIRouter()


async def _apply_to_agent(request: Request) -> str:
    """Rebuild the live engine, or mark the change for the next idle moment."""
    agent = getattr(request.app.state, "agent_session", None)
    if agent is None:
        return "offline"
    try:
        return await agent.apply_settings()
    except Exception:
        logger.exception("Saved model settings could not be applied to the agent")
        return "failed"


@router.get("/llm", response_model=LlmSettingsView)
async def get_llm_settings() -> LlmSettingsView:
    return await asyncio.to_thread(llm_settings.list_llm_settings)


@router.post("/llm/profiles", response_model=LlmSettingsView)
async def create_llm_profile(
    body: LlmProfileCreate, request: Request
) -> LlmSettingsView:
    view = await asyncio.to_thread(llm_settings.create_llm_profile, body)
    view.agent_reload = await _apply_to_agent(request)
    return view


@router.post("/llm/profiles/{profile_id}", response_model=LlmSettingsView)
async def update_llm_profile(
    profile_id: str, body: LlmProfileUpdate, request: Request
) -> LlmSettingsView:
    view = await asyncio.to_thread(llm_settings.update_llm_profile, profile_id, body)
    view.agent_reload = await _apply_to_agent(request)
    return view


@router.post("/llm/profiles/{profile_id}/delete", response_model=LlmSettingsView)
async def delete_llm_profile(profile_id: str, request: Request) -> LlmSettingsView:
    view = await asyncio.to_thread(llm_settings.delete_llm_profile, profile_id)
    view.agent_reload = await _apply_to_agent(request)
    return view


@router.post("/llm/profiles/{profile_id}/activate", response_model=LlmSettingsView)
async def activate_llm_profile(profile_id: str, request: Request) -> LlmSettingsView:
    view = await asyncio.to_thread(llm_settings.activate_llm_profile, profile_id)
    view.agent_reload = await _apply_to_agent(request)
    return view


@router.post("/llm/test", response_model=LlmTestResult)
async def test_llm_profile(body: LlmTestRequest) -> LlmTestResult:
    return await llm_settings.test_llm_profile(body)


@router.get("/llm/catalog", response_model=CatalogProviderList)
async def get_llm_catalog() -> CatalogProviderList:
    return await asyncio.to_thread(llm_catalog.list_providers)


@router.get("/llm/catalog/{provider_id}", response_model=CatalogProviderDetail)
async def get_llm_catalog_provider(provider_id: str) -> CatalogProviderDetail:
    return await asyncio.to_thread(llm_catalog.provider_detail, provider_id)


@router.post("/llm/catalog/refresh", response_model=CatalogProviderList)
async def refresh_llm_catalog() -> CatalogProviderList:
    return await asyncio.to_thread(llm_catalog.list_providers, refresh=True)


__all__ = ["router"]
