"""Shared job/queue state vocabulary.

The service layer and the server job DAO both need the pipeline order and the
terminal status set. Keeping them in ``foundation`` lets use cases validate a
stage suffix without importing the server-side DAO.
"""

from __future__ import annotations

INGEST_TERMINAL_STATUSES = frozenset({"done", "failed", "cancelled"})

#: The linear pipeline. ``start_stage`` selects a suffix of this list.
PIPELINE_STAGES: tuple[str, ...] = ("extract", "markdown", "patent")


def stage_suffix(start_stage: str) -> tuple[str, ...]:
    """Return the stages a job starting at *start_stage* executes."""
    try:
        index = PIPELINE_STAGES.index(start_stage)
    except ValueError as exc:
        raise ValueError(f"unknown pipeline stage: {start_stage!r}") from exc
    return PIPELINE_STAGES[index:]


__all__ = ["INGEST_TERMINAL_STATUSES", "PIPELINE_STAGES", "stage_suffix"]
