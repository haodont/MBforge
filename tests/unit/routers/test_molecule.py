"""HTTP-level tests for the molecule read router (``mbforge.api.http.molecule.molecule``).

Covered endpoints: list, get, by-location, corrections.

Protects: JSON-encoded TEXT columns parsed on read (``labels`` → ``tags``), the
correction audit a SMILES change appends, server-side filtering/sorting/
pagination with evidence back-fill, the central 404 envelope, and the
detection-cache location lookup with its 1-based page conversion.

Molecules are seeded through the store: creating and correcting them are
capabilities now, so the router tests must not depend on a write route.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from mbforge.db.molecules import catalog
from mbforge.db.sqlite.database import DatabaseManager


def test_molecule_get_parses_json_columns_and_reads_the_correction_audit(
    app_client: TestClient, tmp_library
) -> None:
    """JSON TEXT columns are parsed, ``labels`` maps to ``tags``, and a SMILES
    change is readable as an audited correction."""
    root = str(tmp_library)
    catalog.create(root, "CCO", "CCO", "CCO", "Ethanol", "manual")
    db = DatabaseManager.get(root)
    with db.connection() as conn:
        conn.execute(
            "UPDATE molecules SET labels = ?, properties = ? WHERE mol_id = ?",
            ('["tag-1"]', '{"mw": 46.07}', "CCO"),
        )

    molecule = app_client.post(
        "/api/v1/molecule/get",
        json={"library_root": root, "mol_id": "CCO"},
    ).json()["molecule"]
    assert molecule["smiles"] == "CCO"
    assert molecule["tags"] == ["tag-1"]
    assert molecule["properties"] == {"mw": 46.07}
    assert "labels" not in molecule

    catalog.update(root, "CCO", {"smiles": "CCN"})
    corrections = app_client.get(
        "/api/v1/molecule/CCO/corrections",
        params={"library_root": root},
    )
    assert corrections.status_code == 200
    rows = corrections.json()["corrections"]
    assert len(rows) == 1
    assert (rows[0]["field"], rows[0]["old_value"], rows[0]["new_value"]) == (
        "smiles",
        "CCO",
        "CCN",
    )


def test_molecule_list_filters_sorts_backfills_source_doc_and_counts(
    app_client: TestClient, tmp_library
) -> None:
    """List applies server filters/sorting/pagination and back-fills evidence."""
    root = str(tmp_library)
    for mol_id, name in (
        ("m1", "Zeta"),
        ("m2", "Alpha"),
        ("m3", "Beta"),
        ("CCO", "carbonic"),
    ):
        catalog.create(root, mol_id, "CCO", "CCO", name, "manual")
    catalog.update(root, "m3", {"status": "rejected", "activity": 10})

    response = app_client.post(
        "/api/v1/molecule/list",
        json={
            "library_root": root,
            "page": 1,
            "page_size": 1,
            "sort_field": "name",
            "sort_direction": "asc",
            "status": "rejected",
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 1
    assert data["matching_ids"] == ["m3"]
    assert data["items"][0]["name"] == "Beta"
    assert "manual" in data["source_types"]

    db = DatabaseManager.get(root)
    with db.connection() as conn:
        conn.execute(
            """
            INSERT INTO molecule_detections
                (mol_id, doc_id, page, bbox_x0, bbox_y0, bbox_x1, bbox_y1,
                 conf_moldet, context_text)
            VALUES ('CCO', 'doc-42', 0, 0, 0, 1, 1, 0.9, 'nearby text')
            """
        )

    listed = app_client.post(
        "/api/v1/molecule/list",
        json={"library_root": root, "page": 1, "page_size": 10},
    )
    assert listed.status_code == 200
    body = listed.json()
    assert body["total"] == 4
    backfilled = next(m for m in body["items"] if m["mol_id"] == "CCO")
    assert backfilled["source_doc"] == "doc-42"


def test_molecule_get_reports_an_unknown_id_with_the_central_envelope(
    app_client: TestClient, tmp_library
) -> None:
    root = str(tmp_library)
    response = app_client.post(
        "/api/v1/molecule/get",
        json={"library_root": root, "mol_id": "no-such-mol"},
    )
    assert response.status_code == 404, response.text
    data = response.json()
    assert data["success"] is False
    assert data["error_code"] == "not_found"


def test_molecule_by_location_uses_detection_cache_and_converts_page(
    app_client: TestClient, tmp_library
) -> None:
    root = str(tmp_library)
    catalog.create(root, "m1", "CCO", "CCO", "ethanol", "manual")
    db = DatabaseManager.get(root)
    with db.connection() as conn:
        conn.execute(
            "UPDATE molecules SET canonical_smiles = ? WHERE mol_id = ?",
            ("CCO", "m1"),
        )
        conn.execute(
            """
            INSERT INTO molecule_detections
                (mol_id, doc_id, page, bbox_x0, bbox_y0, bbox_x1, bbox_y1,
                 conf_moldet, vlm_verified_esmiles, crop_relpath)
            VALUES ('m1', 'doc-1', 2, 10, 20, 40, 60, 0.82, 'CCO', 'crop.png')
            """
        )

    response = app_client.get(
        "/api/v1/molecule/by-location",
        params={
            "library_root": root,
            "doc_id": "doc-1",
            "page": 3,
            "x0": 15,
            "y0": 25,
            "x1": 35,
            "y1": 55,
        },
    )

    assert response.status_code == 200
    matches = response.json()["matches"]
    # The detection-cache row is the only match in this fixture.
    assert len(matches) == 1
    assert {match["page"] for match in matches} == {3}
    assert all(match["mol_id"] == "m1" for match in matches)
    assert all(match["name"] == "ethanol" for match in matches)

    miss = app_client.get(
        "/api/v1/molecule/by-location",
        params={
            "library_root": root,
            "doc_id": "doc-1",
            "page": 2,
            "x0": 100,
            "y0": 100,
            "x1": 120,
            "y1": 120,
        },
    )
    assert miss.status_code == 200
    assert miss.json()["matches"] == []
