"""Per-attempt cache of normalized molecule candidates.

Extract builds candidates from the detection results once. Markdown and Patent
are separate queue nodes, so without a cache each of them rebuilds the same
candidates from SQL (normalization + correction + evidence join). The cache is
written into the attempt's staging directory and keyed by the evidence id set,
so a retry inside one attempt reuses it while a new attempt (staging cleared)
or changed evidence rebuilds.

The cache is not evidence and is never promoted; it is removed with staging.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from mbforge.domain.molecule import Molecule
from mbforge.domain.types import DetectionSource
from mbforge.foundation.logger import get_logger
from mbforge.service.pipeline.artifacts.json_io import (
    read_json_object,
    write_json_atomic,
)

logger = get_logger("mbforge.service.pipeline.artifacts.candidate_cache")

CACHE_NAME = "_candidates.json"


def evidence_fingerprint(evidence: Sequence[Any]) -> str:
    """Stable fingerprint of the evidence id set, independent of row order."""
    digest = hashlib.sha256()
    for evidence_id in sorted(str(item.evidence_id) for item in evidence):
        digest.update(evidence_id.encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def cache_path(staging_dir: str | Path) -> Path:
    return Path(staging_dir) / CACHE_NAME


def save_candidate_cache(
    staging_dir: str | Path | None,
    doc_id: str,
    evidence: Sequence[Any],
    candidates: Sequence[Molecule],
) -> None:
    """Write the candidate list for this attempt (no-op without staging)."""
    if staging_dir is None:
        return
    payload = {
        "doc_id": doc_id,
        "evidence_fingerprint": evidence_fingerprint(evidence),
        "candidates": [
            {
                "molecule": candidate.to_dict(),
                "detections": [asdict(detection) for detection in candidate.detections],
            }
            for candidate in candidates
        ],
    }
    try:
        write_json_atomic(cache_path(staging_dir), payload)
    except OSError as exc:
        # The cache is an optimization; a read-only staging dir must not fail
        # the stage that would otherwise succeed from SQL.
        logger.warning("Failed to write candidate cache for %s: %s", doc_id, exc)


def load_candidate_cache(
    staging_dir: str | Path | None,
    doc_id: str,
    evidence: Sequence[Any],
) -> list[Molecule] | None:
    """Return cached candidates when the attempt and evidence still match."""
    if staging_dir is None:
        return None
    payload = read_json_object(cache_path(staging_dir), label="candidate cache")
    if payload is None:
        return None
    if payload.get("doc_id") != doc_id:
        return None
    if payload.get("evidence_fingerprint") != evidence_fingerprint(evidence):
        return None
    items = payload.get("candidates")
    if not isinstance(items, list):
        return None
    try:
        return [_candidate_from_payload(item) for item in items]
    except (TypeError, ValueError, KeyError) as exc:
        logger.warning("Ignoring malformed candidate cache for %s: %s", doc_id, exc)
        return None


def _candidate_from_payload(item: Any) -> Molecule:
    if not isinstance(item, dict):
        raise TypeError("candidate cache entry must be an object")
    molecule = item.get("molecule")
    detections = item.get("detections", [])
    if not isinstance(molecule, dict) or not isinstance(detections, list):
        raise ValueError("candidate cache entry has no molecule/detections")
    candidate = Molecule.from_dict(molecule)
    candidate.detections = [
        DetectionSource(**detection)
        for detection in detections
        if isinstance(detection, dict)
    ]
    return candidate


__all__ = [
    "CACHE_NAME",
    "cache_path",
    "evidence_fingerprint",
    "load_candidate_cache",
    "save_candidate_cache",
]
