"""Measurement persistence, split by concern.

``common`` holds the column projection; ``writes`` inserts/replaces a
document's readings; ``queries`` reads them and their attribution state;
``captions`` recognises multi-designation caption text; ``attribution`` writes
one accepted reading -> structure link.
"""

from __future__ import annotations

from . import attribution, captions, common, queries, writes

__all__ = [
    "attribution",
    "captions",
    "common",
    "queries",
    "writes",
]
