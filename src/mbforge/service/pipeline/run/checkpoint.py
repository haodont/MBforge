"""Stage summary files for pipeline observability and report assembly.

Each pipeline stage writes a small ``_stage_<name>.json`` summary into the
document's staging directory (``storage/{doc_id}/.staging/``). The summaries
are reconciled into the published ``report.json`` when a document generation
finishes; they are not a resume mechanism — the queue owns which stages run.

Staging is per document, not per run: the enqueue path clears it when a new
generation starts, so a summary always describes the current attempt's work.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mbforge.foundation.layout import LibraryLayout
from mbforge.foundation.logger import get_logger
from mbforge.service.pipeline import stages as _stage_modules  # noqa: F401
from mbforge.service.pipeline.composition import effective_stage_names
from mbforge.service.pipeline.stage import ORDER as _REGISTRY_ORDER

logger = get_logger("mbforge.service.pipeline.run.checkpoint")

# Canonical execution order, DERIVED from the stage registry
# (mbforge.service.pipeline.stage).
# Importing the stage package here guarantees the registry is populated
# for every consumer of STAGE_ORDER (queue facade validation, summary readers,
# tests) even when the runner has not been imported yet.
# Registry order is the current execution order. Summary walks and next-stage
# decisions use ``effective_stage_names()`` so one composition controls both.
STAGE_ORDER: list[str] = _REGISTRY_ORDER

# Filename prefix for per-stage summary files inside the staging dir.
_SUMMARY_PREFIX = "_stage_"
_SUMMARY_SUFFIX = ".json"


def summary_path(staging_dir: Path | None, stage_name: str) -> Path | None:
    """Return the summary file path for *stage_name*, or None if no staging dir."""
    if staging_dir is None:
        return None
    return staging_dir / f"{_SUMMARY_PREFIX}{stage_name}{_SUMMARY_SUFFIX}"


def save_stage_summary(
    staging_dir: Path | None,
    stage_name: str,
    *,
    status: str,
    elapsed_ms: int = 0,
    message: str = "",
    context: dict[str, Any] | None = None,
    error_code: str | None = None,
) -> None:
    """Write a stage summary JSON file into the staging directory.

    The summary is a small, human-readable record of what the stage produced.
    It is intentionally separate from the heavy artifacts (extracted text,
    molecule candidates) — those live in their own canonical locations; the
    summary only captures metadata and stats.
    """
    path = summary_path(staging_dir, stage_name)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "stage": stage_name,
        "status": status,
        "elapsed_ms": elapsed_ms,
        "message": message,
    }
    if error_code:
        payload["error_code"] = error_code
    if context:
        payload["context"] = context
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.debug("Stage summary saved: %s (%s)", path, status)


def load_stage_summary(
    staging_dir: Path | None, stage_name: str
) -> dict[str, Any] | None:
    """Load a previously saved stage summary, or ``None`` if absent."""
    path = summary_path(staging_dir, stage_name)
    if path is None or not path.is_file():
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Failed to load stage summary %s: %s", path, exc)
        return None
    return loaded if isinstance(loaded, dict) else None


def collect_all_summaries(
    staging_dir: Path | None,
) -> dict[str, dict[str, Any]]:
    """Load every stage summary into a ``{stage_name: payload}`` dict."""
    result: dict[str, dict[str, Any]] = {}
    for name in effective_stage_names():
        summary = load_stage_summary(staging_dir, name)
        if summary is not None:
            result[name] = summary
    return result


def _load_published_report(library_root: str | Path, doc_id: str) -> dict[str, Any]:
    """Load the current ``report.json`` as a base, or ``{}``.

    Decoupled runs publish one stage subset at a time (import → Extract +
    Markdown, then a Patent-only run), and each new generation clears staging,
    so the new summaries only cover their own stages. Merging onto the
    published report keeps earlier stages' metadata instead of resetting it.
    """
    path = LibraryLayout(library_root).report_json(doc_id)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Failed to load existing report %s: %s", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def merge_report(
    staging_dir: Path | None,
    *,
    doc_id: str,
    library_root: str | Path,
) -> dict[str, Any]:
    """Merge all stage summaries into a single readable report dict.

    The report is the authoritative ``report.json`` content.
    It consolidates per-stage timing, status, and statistics into one
    JSON-serializable dict that the caller writes to
    ``storage/{doc_id}/report.json``. The previously published report is the
    base, so an attempt that schedules only some stages (e.g. a Patent-only
    analysis) preserves the other stages' entries and metadata.
    """

    base = _load_published_report(library_root, doc_id)
    summaries = collect_all_summaries(staging_dir)
    stages_payload: dict[str, Any] = dict(base.get("stages") or {})
    for name in effective_stage_names():
        s = summaries.get(name)
        if s is None:
            continue
        stages_payload[name] = {
            "status": s.get("status", "unknown"),
            "elapsed_ms": s.get("elapsed_ms", 0),
            "message": s.get("message", ""),
            "context": s.get("context"),
        }
    total_duration_ms = sum(
        int(entry.get("elapsed_ms", 0) or 0)
        for entry in stages_payload.values()
        if isinstance(entry, dict)
    )

    # The current endpoint is Patent; the report keeps its stats and falls
    # back to the previously published values when this attempt did not run
    # Patent.
    endpoint_ctx = summaries.get("patent", {}).get("context") or {}
    extract_ctx = summaries.get("extract", {}).get("context") or {}

    report: dict[str, Any] = {
        "doc_id": doc_id,
        "page_count": extract_ctx.get("page_count", base.get("page_count", 0)),
        "parser": extract_ctx.get("parser", base.get("parser", "")),
        "title": extract_ctx.get("title", base.get("title", "")),
        "duration_ms": total_duration_ms,
        "stages": stages_payload,
        "molecule_count": endpoint_ctx.get(
            "molecule_count", base.get("molecule_count", 0)
        ),
        "activity_count": endpoint_ctx.get(
            "measurement_count", base.get("activity_count", 0)
        ),
        "structure_role_counts": endpoint_ctx.get(
            "structure_role_counts", base.get("structure_role_counts")
        ),
    }

    return report


def write_merged_report(
    staging_dir: Path | None,
    *,
    doc_id: str,
    library_root: str | Path,
) -> Path:
    """Write the merged report to ``storage/{doc_id}/report.json``.

    Returns the path of the written file.
    """

    report = merge_report(staging_dir, doc_id=doc_id, library_root=library_root)
    report_path = LibraryLayout(library_root).report_json(doc_id)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    logger.info("Merged report written: %s", report_path)
    return report_path
