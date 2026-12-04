"""Unit tests for services.molecule.queries read paths.

Covers ``molecules_by_location`` reading the v2 run branches restored with
SQL source evidence — page-basis conversion, the persistable-candidate
filter, the interactive cache union (with dedupe of the persist-time
mirror) and the containment rule shared with the legacy SQL path.
"""

from __future__ import annotations

from pathlib import Path

from mbforge.db.sqlite.database import DatabaseManager
from mbforge.domain.molecule import Molecule
from mbforge.domain.types import DetectionSource
from mbforge.service.pipeline.extract.text import ExtractedDocument, PageContent
from mbforge.service.use_cases.molecule.queries import molecules_by_location
from tests.unit.v2_artifact_helpers import publish_v2_run

# Router bbox tuple; STORED_BOX contains QUERY on both axes. Values are PDF points.
QUERY = (15.0, 35.0, 25.0, 55.0)
STORED_BOX = (10.0, 20.0, 40.0, 60.0)


def _candidate(
    page: int | None = 2,
    bbox: tuple[float, float, float, float] | None = STORED_BOX,
    canonical: str = "CCOc1ccc(C)cc1",
    status: str = "pending",
    properties: dict | None = None,
) -> Molecule:
    return Molecule(
        canonical_smiles=canonical,
        esmiles=f"{canonical}<sep>",
        name="EtOH",
        sources=["image"],
        detections=[
            DetectionSource(
                source="image",
                page=page,
                bbox=bbox,
                image_path="crops/etoh.png",
                confidence=0.9,
                conf_moldet=0.9,
            )
        ],
        status=status,
        properties={"structure_role": "complete"} if properties is None else properties,
    )


def _save_index(tmp_path: Path, doc_id: str, candidates: list[Molecule]) -> None:
    extracted = ExtractedDocument(
        raw_text="...",
        page_count=4,
        parser="pymupdf+ocr",
        pages=[PageContent(page_num=3, text="page text")],
    )
    publish_v2_run(
        tmp_path,
        doc_id,
        extracted,
        candidates,
        {"molecule_count": len(candidates)},
        width=200.0,
        height=100.0,
    )


def _insert_cache_row(
    conn, mol_id: str | None, page: int, box: tuple[float, float, float, float]
) -> None:
    conn.execute(
        """
        INSERT INTO molecule_detections
            (mol_id, doc_id, page, bbox_x0, bbox_y0, bbox_x1, bbox_y1,
             crop_relpath, conf_moldet, conf_molscribe, vlm_verified_esmiles)
        VALUES (?, 'doc-1', ?, ?, ?, ?, ?, 'crops/cache.png', ?, ?, 'CCOc1ccc(C)cc1')
        """,
        (mol_id, page, *box, 0.9, 0.9),
    )


def test_by_location_reads_published_run_with_cache_union(tmp_path: Path) -> None:
    """One usage run covers every read path of ``molecules_by_location``.

    Both sides of the cache union appear (persist-time mirror deduped away,
    interactive row kept), the artifact page basis converts 0-based → public
    1-based page, and the persistable-candidate filter decides which branch
    candidates are returned.
    """
    rich_root = tmp_path / "rich"
    _save_index(rich_root, "doc-1", [_candidate()])

    db = DatabaseManager.get(str(rich_root))
    db.initialize()
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO molecules (mol_id, smiles, name, canonical_smiles) "
            "VALUES ('CCOc1ccc(C)cc1', 'CCOc1ccc(C)cc1', 'ethoxy-toluene', 'CCOc1ccc(C)cc1')"
        )
        # Persist-time mirror of the primary detection — must dedupe away.
        _insert_cache_row(conn, "CCOc1ccc(C)cc1", 2, STORED_BOX)
        # Interactive recognition row on the same page — different stored box
        # that still contains the query box.
        _insert_cache_row(conn, None, 2, (12.0, 18.0, 45.0, 65.0))

    matches = molecules_by_location(str(rich_root), "doc-1", 3, QUERY)

    assert len(matches) == 2
    index_match = next(m for m in matches if m["mol_id"] == "CCOc1ccc(C)cc1")
    # 0-based artifact page → 1-based public page; identity follows persist.
    assert index_match["page"] == 3
    assert index_match["canonical_smiles"] == "CCOc1ccc(C)cc1"
    assert index_match["name"] == "ethoxy-toluene"  # refreshed from the molecules row
    assert index_match["confidence"] == 0.9
    assert index_match["bbox"] == {
        "x0": 10.0,
        "y0": 20.0,
        "x1": 40.0,
        "y1": 60.0,
    }
    assert index_match["crop_url"] and "etoh.png" in index_match["crop_url"]

    cache_match = next(m for m in matches if m["mol_id"] is None)
    assert (
        cache_match["canonical_smiles"] == "CCOc1ccc(C)cc1"
    )  # from vlm_verified_esmiles
    assert cache_match["name"] == ""  # no molecules row, no mol_id fallback
    assert cache_match["confidence"] == 0.9
    assert cache_match["crop_url"] and "cache.png" in cache_match["crop_url"]

    # --- persistable-candidate filter: a run that also holds dropped rows ---
    filtered_root = tmp_path / "filtered"
    _save_index(
        filtered_root,
        "doc-1",
        [
            _candidate(),  # persistable: appears
            _candidate(
                canonical="CCC", status="rejected", bbox=(100.0, 70.0, 120.0, 90.0)
            ),  # dropped
            _candidate(
                canonical="CCNc1ccc(C)cc1",
                bbox=(130.0, 70.0, 150.0, 90.0),
                properties={"structure_role": "fragment"},
            ),  # dropped
            _candidate(canonical="CCF", page=None),  # dropped: no page
            _candidate(canonical="CCCl", bbox=None),  # dropped: no bbox
        ],
    )

    filtered = molecules_by_location(str(filtered_root), "doc-1", 3, QUERY)

    assert [m["mol_id"] for m in filtered] == ["CCOc1ccc(C)cc1"]
    # Pre-persist candidates have no molecules row: name falls back to mol_id.
    assert filtered[0]["name"] == "CCOc1ccc(C)cc1"
    assert filtered[0]["crop_url"] and "etoh.png" in filtered[0]["crop_url"]

    # --- containment: the stored box must CONTAIN the query box, right page ---
    contain_root = tmp_path / "contain"
    _save_index(contain_root, "doc-1", [_candidate()])

    # Partially overlapping query box: same predicate as the legacy SQL path.
    assert (
        molecules_by_location(str(contain_root), "doc-1", 3, (15.0, 35.0, 25.0, 61.0))
        == []
    )
    # Right page required: stored detection page is 0-based 2 → public 3.
    assert molecules_by_location(str(contain_root), "doc-1", 2, QUERY) == []
