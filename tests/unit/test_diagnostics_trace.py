"""Diagnostics trace correlation regression tests.

Covers item 11 of the audit: every diagnostic record should be correlatable
across a run via doc_id.
"""

from __future__ import annotations

import logging
from pathlib import Path

from mbforge.foundation.logger import (
    _record_to_diagnostic,
    reset_trace,
    set_trace,
)


def _log_record(
    name: str = "mbforge.test.trace",
    level: int = logging.ERROR,
    message: str = "boom",
) -> logging.LogRecord:
    return logging.LogRecord(
        name=name,
        level=level,
        pathname=__file__,
        lineno=1,
        msg=message,
        args=(),
        exc_info=None,
    )


def test_trace_correlation_flows_into_diagnostic_records() -> None:
    """Diagnostic records carry the active trace doc_id, and ``reset_trace``
    restores the previous (empty) correlation."""
    token = set_trace(doc_id="doc-42")
    try:
        rec = _record_to_diagnostic(_log_record())
        assert rec["doc_id"] == "doc-42"
    finally:
        reset_trace(token)

    assert rec["level"] == "ERROR"
    assert rec["logger"] == "mbforge.test.trace"
    assert rec["message"] == "boom"

    # A second trace is visible while set, and gone after reset.
    token = set_trace(doc_id="doc-1")
    try:
        assert _record_to_diagnostic(_log_record())["doc_id"] == "doc-1"
    finally:
        reset_trace(token)
    assert _record_to_diagnostic(_log_record())["doc_id"] is None


def test_push_diagnostic_preserves_trace_fields(tmp_path: Path) -> None:
    """push_diagnostic passes caller-supplied doc_id through."""
    from mbforge.foundation.logger import get_diagnostic_by_id, push_diagnostic

    seq = push_diagnostic(
        {
            "level": "WARNING",
            "message": "provider retry exhausted",
            "category": "backends.ocr",
            "doc_id": "doc-7",
        }
    )
    rec = get_diagnostic_by_id(seq)
    assert rec is not None
    assert rec["doc_id"] == "doc-7"
