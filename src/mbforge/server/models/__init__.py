"""In-process model status (infra layer).

The status store tracks per-model readiness and the sanitized failure reason so
download/load outcome reporting has one writer. Backend singletons are imported
lazily inside their own modules, so importing this package never pulls in
torch/transformers at app startup.
"""

# Tests:
#   tests/unit/core/test_model_state.py

from __future__ import annotations

from mbforge.server.models.state import (
    ensure,
    get_all,
    get_error,
    is_ready,
    set_model_status,
)

__all__ = [
    "ensure",
    "get_all",
    "get_error",
    "is_ready",
    "set_model_status",
]
