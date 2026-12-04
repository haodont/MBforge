"""Molecule persistence, split by concern.

``catalog`` owns the ``molecules`` rows, CRUD, stats and identity lookups;
``search`` the FTS/substructure/similarity queries; ``detections`` the
detection-cache reads; ``designations`` the printed labels a document's
structures carry; ``corrections`` the correction audit; ``evidence`` the
molecule-keyed evidence projection.
"""

from __future__ import annotations

from . import catalog, corrections, designations, detections, evidence, search

__all__ = [
    "catalog",
    "corrections",
    "designations",
    "detections",
    "evidence",
    "search",
]
