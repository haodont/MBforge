"""One-shot connection probe for a configured chat endpoint.

The workbench's "test" button uses the same PydanticAI model object the agent
will use, with a tiny output budget, so a successful probe proves the base URL,
credential and chat-completions shape rather than merely a TCP connection.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from pydantic_ai import Agent
from pydantic_ai.settings import ModelSettings

from .config import ProviderSettings
from .model import build_model


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    latency_ms: int
    message: str


async def probe_provider(settings: ProviderSettings) -> ProbeResult:
    """Run one minimal chat completion and report the endpoint's answer."""
    started = time.monotonic()
    timeout = min(max(settings.request_timeout, 1.0), 20.0)
    try:
        agent: Agent[None, str] = Agent(
            build_model(settings),
            instructions="You are a connection check. Reply with exactly OK.",
            model_settings=ModelSettings(
                temperature=0.0,
                max_tokens=32,
                request_timeout=timeout,
            ),
        )
        await asyncio.wait_for(
            agent.run("Reply with exactly OK."),
            timeout=timeout + 1.0,
        )
    except Exception as exc:  # noqa: BLE001 - the probe reports the failure as data
        message = str(exc).strip() or type(exc).__name__
        if settings.api_key:
            message = message.replace(settings.api_key, "***")
        return ProbeResult(
            ok=False,
            latency_ms=int((time.monotonic() - started) * 1000),
            message=message[:500],
        )
    return ProbeResult(
        ok=True,
        latency_ms=int((time.monotonic() - started) * 1000),
        message=f"Connected to {settings.model}.",
    )


__all__ = ["ProbeResult", "probe_provider"]
