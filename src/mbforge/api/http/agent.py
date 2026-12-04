"""``/api/v1/agent`` — the workbench's window onto the in-process agent.

Plan: ``docs/plan-web-first-agent.md`` §15.2. Two reads (``state`` snapshot,
``events`` SSE stream) plus the five §4 session actions. Nothing here decides
agent behaviour: the routes forward a typed action to the session and project the
hub's buffered stream onto SSE, so ``id=seq`` makes ``Last-Event-ID`` exactly the
``after=<seq>`` replay cursor.

Offline is a normal business state, not an error: ``GET /state`` answers 200 with
``engine="offline"`` so the chat surface can render "the agent is not running"
instead of a toast. Sending an action *is* a failure — there is no child to
receive it — so it takes the repo's typed ``ConflictError`` (409) path.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Header, Query, Request
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from mbforge.api.http._path_utils import resolve_library_root
from mbforge.contracts.agent import (
    AbortAction,
    AgentState,
    FollowUpAction,
    InterruptResponseAction,
    PromptAction,
    SteerAction,
    to_sse,
)
from mbforge.foundation.errors import ConflictError
from mbforge.foundation.logger import get_logger
from mbforge.service.use_cases.pipeline import ingest
from mbforge.service.use_cases.review_queue import stats_summary

logger = get_logger(__name__)
router = APIRouter()

#: Queue rows that mean the pipeline is working right now versus waiting.
_ACTIVE_STATUSES = ("processing",)
_BACKLOG_STATUSES = ("pending", "blocked")


def _hub(request: Request) -> Any:
    return getattr(request.app.state, "event_hub", None)


def _agent(request: Request) -> Any:
    return getattr(request.app.state, "agent_session", None)


def _cursor(last_event_id: str | None, after: int) -> int:
    """``Last-Event-ID`` wins over ``?after=``: a browser reconnect is more
    specific than a hand-written query, and it is what keeps a stream gapless."""
    if last_event_id:
        try:
            return max(int(last_event_id), 0)
        except ValueError:
            logger.debug("Ignoring a non-numeric Last-Event-ID: %s", last_event_id)
    return max(after, 0)


def _count(keys: tuple[str, ...], by_status: dict[str, int]) -> int:
    return sum(int(by_status.get(key, 0) or 0) for key in keys)


def _library_counts(root: str) -> dict[str, Any]:
    """Read the review and ingest stores. A count that cannot be resolved stays
    ``None`` — the contract says the library half is best-effort alongside a
    stream that must come up even when the database is busy."""
    counts: dict[str, Any] = {
        "review_pending": None,
        "queue_active": None,
        "queue_backlog": None,
    }
    try:
        counts["review_pending"] = stats_summary(root).get("pending")
    except Exception as exc:  # noqa: BLE001 - a state snapshot must still answer
        logger.warning("Review pending count unavailable: %s", exc)
    try:
        snapshot = ingest.queue_snapshot(root)
        by_status = snapshot.get("by_status") or {}
        counts["queue_active"] = _count(_ACTIVE_STATUSES, by_status)
        counts["queue_backlog"] = _count(_BACKLOG_STATUSES, by_status)
    except Exception as exc:  # noqa: BLE001 - a state snapshot must still answer
        logger.warning("Queue counts unavailable: %s", exc)
    return counts


@router.get("/state", response_model=AgentState)
async def agent_state(
    request: Request,
    library_root: str | None = Query(default=None),
) -> AgentState:
    """One snapshot: the agent's engine half plus the backend's own counts."""
    agent = _agent(request)
    engine: dict[str, Any] = (
        agent.snapshot() if agent is not None else {"engine": "offline"}
    )
    try:
        root = str(resolve_library_root(library_root))
        counts = await asyncio.to_thread(_library_counts, root)
    except Exception as exc:  # noqa: BLE001 - an unresolvable library is still offline state
        logger.warning("Agent state could not resolve the library: %s", exc)
        counts = {}
    return AgentState.model_validate({**engine, **counts})


@router.get("/events")
async def agent_events(
    request: Request,
    after: int = Query(default=0, ge=0, description="Replay cursor: only seq > after."),
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> EventSourceResponse:
    """SSE for the §4 event stream: replay the ring, then follow it live."""
    hub = _hub(request)
    if hub is None:
        msg = "The agent event hub is not mounted on this application."
        raise ConflictError(msg)
    cursor = _cursor(last_event_id, after)

    async def stream() -> AsyncIterator[dict[str, str]]:
        position = cursor
        live = hub.subscribe()
        try:
            for event in hub.after(position):
                position = event.seq
                yield _frame(event)
            async for event in live:
                if event.seq <= position:
                    continue
                position = event.seq
                yield _frame(event)
        finally:
            await live.aclose()

    return EventSourceResponse(stream())


def _frame(event: Any) -> dict[str, str]:
    """Map one contract event onto its SSE fields (§4: id=seq, event=kind)."""
    event_id, kind, data = to_sse(event)
    return {"id": event_id, "event": kind, "data": data}


async def _dispatch(request: Request, action: BaseModel) -> dict[str, Any]:
    agent = _agent(request)
    if agent is None or not agent.running:
        engine = agent.engine if agent is not None else "offline"
        msg = "The agent is not running, so this session action has no recipient."
        raise ConflictError(msg, detail=engine, context={"engine": engine})
    await agent.send(action)
    payload = action.model_dump(mode="json")
    return {"success": True, "type": payload.get("type"), "state": agent.snapshot()}


@router.post("/prompt")
async def agent_prompt(request: Request, body: PromptAction) -> dict[str, Any]:
    """Start a turn."""
    return await _dispatch(request, body)


@router.post("/steer")
async def agent_steer(request: Request, body: SteerAction) -> dict[str, Any]:
    """Change direction mid-run without interrupting the current turn."""
    return await _dispatch(request, body)


@router.post("/follow_up")
async def agent_follow_up(request: Request, body: FollowUpAction) -> dict[str, Any]:
    """Queue a turn to run after the current one settles."""
    return await _dispatch(request, body)


@router.post("/interrupt_response")
async def agent_interrupt_response(
    request: Request, body: InterruptResponseAction
) -> dict[str, Any]:
    """Answer or dismiss one pending interrupt by id."""
    return await _dispatch(request, body)


@router.post("/abort")
async def agent_abort(request: Request, body: AbortAction) -> dict[str, Any]:
    """Stop the running turn."""
    return await _dispatch(request, body)


#: The §4 action models; each POST body above is one member of ``SessionAction``.
ACTION_MODELS: tuple[type[BaseModel], ...] = (
    PromptAction,
    SteerAction,
    FollowUpAction,
    InterruptResponseAction,
    AbortAction,
)
