"""DTOs for the workbench's model settings.

The HTTP surface is intentionally key-free: a profile view reports only whether
a key is stored. A browser never receives a credential it did not type.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class LlmProfileView(BaseModel):
    id: str
    name: str
    provider: str
    model: str
    base_url: str
    has_api_key: bool = False
    temperature: float
    top_p: float
    max_tokens: int | None = None
    request_timeout: float
    context_window: int
    active: bool = False


class LlmSettingsView(BaseModel):
    profiles: list[LlmProfileView] = Field(default_factory=list)
    active_id: str | None = None
    #: Filled by a mutation: applied | pending | offline | failed.
    agent_reload: str | None = None


class LlmProfileCreate(BaseModel):
    name: str = ""
    provider: str = "openai_compatible"
    model: str
    base_url: str
    api_key: str = ""
    temperature: float = 0.7
    top_p: float = 1.0
    max_tokens: int | None = None
    request_timeout: float = 60.0
    context_window: int = 128_000


class LlmProfileUpdate(BaseModel):
    """Partial update; ``api_key=None`` keeps the stored key, ``\"\"`` clears it."""

    name: str | None = None
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    request_timeout: float | None = None
    context_window: int | None = None


class LlmTestRequest(BaseModel):
    profile_id: str | None = None
    provider: str = "openai_compatible"
    model: str = ""
    base_url: str = ""
    #: ``None`` reuses the profile's stored key when ``profile_id`` names one.
    api_key: str | None = None
    temperature: float = 0.7
    top_p: float = 1.0
    max_tokens: int | None = None
    request_timeout: float = 60.0
    context_window: int = 128_000


class LlmTestResult(BaseModel):
    ok: bool
    latency_ms: int
    message: str


class CatalogProvider(BaseModel):
    id: str
    name: str
    api: str = ""
    env: list[str] = Field(default_factory=list)
    doc: str = ""
    compatible: bool = False
    model_count: int = 0


class CatalogModel(BaseModel):
    id: str
    name: str
    family: str = ""
    context_window: int | None = None
    max_tokens: int | None = None
    tool_call: bool = False
    reasoning: bool = False
    attachment: bool = False
    release_date: str = ""
    modalities: dict[str, object] = Field(default_factory=dict)


class CatalogProviderList(BaseModel):
    providers: list[CatalogProvider] = Field(default_factory=list)
    fetched_at: int = 0
    stale: bool = False
    source: str = ""


class CatalogProviderDetail(BaseModel):
    provider: CatalogProvider
    models: list[CatalogModel] = Field(default_factory=list)
    fetched_at: int = 0
    stale: bool = False
    source: str = ""
