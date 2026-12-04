"""In-memory fan-out for the §4 agent event stream.

Plan: ``docs/plan-web-first-agent.md`` §15.2. The hub is the backend's only copy
of the recent stream: the relay persists its own ``events.jsonl`` (so a restart can
re-mint ``seq``) and ``RelayProcess`` feeds that file back in through ``restore``
before spawning a child, which is what makes a reload after a restart replayable.

Two rules shape the implementation. The ring is bounded, so a long session cannot
grow the process's memory without limit — a client that lags further than the ring
must full-resync from ``GET /api/v1/agent/state``, which is exactly what the
contract's ``last_seq`` note says. And a slow subscriber is dropped instead of
back-pressuring the reader: one stalled SSE connection must not stop the relay's
stdout from being drained, because a blocked pipe eventually blocks the child.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Sequence

from mbforge.contracts.agent import AgentEvent
from mbforge.foundation.logger import get_logger

logger = get_logger(__name__)

#: §15.2 ring size; matches the relay's own events.jsonl cap.
BUFFER_LIMIT = 2000

#: Per-subscriber backlog before it is considered stalled.
SUBSCRIBER_LIMIT = 512


class EventHub:
    """Bounded event ring plus a set of live subscriber queues."""

    def __init__(self, *, maxlen: int = BUFFER_LIMIT) -> None:
        self._buffer: deque[AgentEvent] = deque(maxlen=maxlen)
        self._subscribers: set[asyncio.Queue[AgentEvent]] = set()

    @property
    def last_seq(self) -> int:
        """Highest buffered sequence number, or 0 when nothing is buffered."""
        return self._buffer[-1].seq if self._buffer else 0

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def publish(self, event: AgentEvent) -> None:
        """Buffer one validated event and hand it to every live subscriber."""
        self._buffer.append(event)
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                self._subscribers.discard(queue)
                logger.debug(
                    "Dropped a stalled agent-event subscriber at seq %s", event.seq
                )

    def restore(self, events: Sequence[AgentEvent]) -> int:
        """Seed the ring from the persisted log so a restart can still replay it.

        Returns how many events were taken. Anything at or below the current
        high-water mark is skipped: re-starting the child must not duplicate the tail
        the ring already holds, and a browser cursor is only meaningful against one
        monotonic run. Subscribers are deliberately not notified — this runs before
        a connection exists, and a live one has already seen those events.
        """
        taken = 0
        for event in events:
            if self._buffer and event.seq <= self._buffer[-1].seq:
                continue
            self._buffer.append(event)
            taken += 1
        return taken

    def after(self, seq: int) -> list[AgentEvent]:
        """Return the buffered tail strictly after ``seq``, oldest first."""
        floor = max(seq, 0)
        return [event for event in self._buffer if event.seq > floor]

    def subscribe(self) -> AsyncIterator[AgentEvent]:
        """Open a live subscription; registration happens before the caller awaits.

        The queue is attached here rather than on the first ``__anext__`` so a
        publisher cannot slip between replay and subscription. Detaching happens
        in the generator's ``finally``, so a closed or cancelled SSE response
        still releases its queue.
        """
        queue: asyncio.Queue[AgentEvent] = asyncio.Queue(maxsize=SUBSCRIBER_LIMIT)
        self._subscribers.add(queue)
        return self._drain(queue)

    async def _drain(
        self, queue: asyncio.Queue[AgentEvent]
    ) -> AsyncIterator[AgentEvent]:
        try:
            while True:
                yield await queue.get()
        finally:
            self._subscribers.discard(queue)


__all__ = ["BUFFER_LIMIT", "EventHub"]
