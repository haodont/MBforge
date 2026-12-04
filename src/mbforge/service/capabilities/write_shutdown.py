"""Shut the backend down from inside it, through its own lifespan.

``backend_control stop`` can only *kill* a backend (``taskkill /F``), which skips
``orchestrate_shutdown``: the queue worker, the executor drain and the model
backends are torn down by the OS instead of in order. On Windows ``SIGTERM`` is
a hard kill too, so no external signal reaches the graceful path there.

uvicorn already owns that path: ``Server.handle_exit`` sets ``should_exit``, the
serve loop stops accepting, and the lifespan's ``finally`` calls
``orchestrate_shutdown(timeout=30)``. This capability reaches the *same* handler
instead of adding a second shutdown implementation.

The backend runs as a single process, so there is one target: this process.
On Windows the only signal a process may deliver to itself is ``SIGBREAK``:
``signal.raise_signal(SIGBREAK)`` runs the handler uvicorn registered
(``HANDLED_SIGNALS`` includes ``SIGBREAK`` on win32), while ``CTRL_C_EVENT``
cannot even be registered (measured: ``ValueError: invalid signal value``).
On POSIX ``SIGTERM`` reaches the same handler.

Never tear the process down inside the request that asked for it: the handler
answers first and raises the signal on a later event-loop turn.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys

from pydantic import BaseModel

from mbforge.foundation.logger import get_logger
from mbforge.service.capabilities.registry import (
    Capability,
    CapabilityContext,
    CapabilityResult,
    register,
)

logger = get_logger(__name__)


class ShutdownBackendInput(BaseModel):
    """No options: the backend is a single process."""


class ShutdownBackendOutput(BaseModel):
    status: str = "shutdown_requested"
    pid: int
    signal_used: str
    ordered: bool = True


def _deliver_self() -> str:
    """Deliver the graceful-shutdown signal to this process; return its name."""
    if sys.platform == "win32":
        # Only SIGBREAK may be raised into this process, and uvicorn registers
        # it on win32 (measured; CTRL_C_EVENT cannot be).
        signal.raise_signal(signal.SIGBREAK)
        return "SIGBREAK"
    os.kill(os.getpid(), signal.SIGTERM)
    return "SIGTERM"


async def _shutdown_backend(
    _context: CapabilityContext, _payload: ShutdownBackendInput
) -> CapabilityResult:
    self_pid = os.getpid()
    loop = asyncio.get_running_loop()
    loop.call_later(0.05, lambda: asyncio.ensure_future(_deliver_async()))
    logger.info("shutdown requested for pid %d", self_pid)
    return CapabilityResult(
        data=ShutdownBackendOutput(
            status="shutdown_requested",
            pid=self_pid,
            signal_used="SIGBREAK" if sys.platform == "win32" else "SIGTERM",
            ordered=True,
        )
    )


async def _deliver_async() -> None:
    await asyncio.sleep(0)
    try:
        _deliver_self()
    except Exception as exc:  # noqa: BLE001 - report, never crash the server
        logger.warning("shutdown signal failed (%s)", exc)


register(
    Capability(
        name="shutdown_backend",
        description=(
            "Shut this backend down through its own lifespan instead of an OS "
            "kill, so the queue worker, executor drain and model backends stop "
            "in order."
        ),
        input_model=ShutdownBackendInput,
        output_model=ShutdownBackendOutput,
        mutating=True,
        handler=_shutdown_backend,
    )
)
