"""Chemistry reads: the ``mbforge.api.http.molecule.chem`` routes the workbench
renders with, plus the search services the ``search_molecules`` capability uses.

Protects: every async route offloads its blocking RDKit work to
``asyncio.to_thread``, the request models accept the frontend camelCase/short
aliases, batch/legacy SMILES validation exposes both the legacy and the frontend
field names, and substructure/similarity search reject an invalid query SMILES
instead of returning matches.
"""

from __future__ import annotations

import asyncio

import pytest

from mbforge.api.http.molecule.chem import (
    properties,
    smiles_to_image,
    validate_smiles,
)
from mbforge.service.dto.chem import (
    SimilaritySearchRequest,
    SmilesImageRequest,
    SmilesRequest,
    SubstructureSearchRequest,
    ValidateSmilesRequest,
)
from mbforge.service.use_cases.chem.chem import (
    draw_smiles_sync as _draw_smiles_sync,
)
from mbforge.service.use_cases.chem.chem import (
    properties_sync as _properties_sync,
)
from mbforge.service.use_cases.chem.chem import (
    similarity_search_sync as _similarity_search_sync,
)
from mbforge.service.use_cases.chem.chem import (
    substructure_search_sync as _substructure_search_sync,
)
from mbforge.service.use_cases.chem.chem import (
    validate_smiles_sync as _validate_smiles_sync,
)


def _capture_to_thread(monkeypatch: pytest.MonkeyPatch):
    """Patch asyncio.to_thread so callers can inspect what was offloaded."""
    calls: list[tuple[object, tuple, dict]] = []

    async def _fake_to_thread(func, *args, **kwargs):
        calls.append((func, args, kwargs))
        return {"_fake": True}

    monkeypatch.setattr(asyncio, "to_thread", _fake_to_thread)
    return calls


def test_chem_routes_offload_to_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """Async chemistry routes delegate blocking RDKit work to asyncio.to_thread."""
    cases = [
        (
            "validate_smiles",
            validate_smiles,
            _validate_smiles_sync,
            ValidateSmilesRequest(smiles="CCO"),
        ),
        ("properties", properties, _properties_sync, SmilesRequest(smiles="CCO")),
        (
            "smiles_to_image",
            smiles_to_image,
            _draw_smiles_sync,
            SmilesImageRequest(smiles="CCO"),
        ),
    ]
    calls = _capture_to_thread(monkeypatch)

    for index, (name, handler, sync_func, body) in enumerate(cases):
        result = asyncio.run(handler(body))

        assert result == {"_fake": True}, name
        assert len(calls) == index + 1, name
        assert calls[-1][0] is sync_func, name


def test_draw_smiles_renders_markush_wildcards_as_svg() -> None:
    result = _draw_smiles_sync("*c1ccc(*)nc1", 360, 240)

    assert result.success is True
    assert "<svg" in result.svg


def test_smiles_to_image_rejects_invalid_smiles() -> None:
    result = asyncio.run(smiles_to_image(SmilesImageRequest(smiles="not-smiles")))

    assert result.success is False
    assert result.error == "invalid SMILES"


def test_validate_smiles_batch_and_legacy_expose_frontend_fields() -> None:
    """Batch validation accepts both ``list`` and legacy ``smiles``.

    An empty request is a ``ValueError``; each response carries the legacy
    (``input``/``valid``) and frontend (``smiles``/``canonical_smiles``) names.
    """
    batch = asyncio.run(
        validate_smiles(ValidateSmilesRequest(list=["CCO", "not-smiles"]))
    )
    assert len(batch) == 2
    assert batch[0].valid is True
    assert batch[0].input == "CCO"
    assert batch[1].valid is False

    single = asyncio.run(validate_smiles(ValidateSmilesRequest(smiles="CCO")))
    assert len(single) == 1
    assert single[0].valid is True

    valid = _validate_smiles_sync(["CCO"])[0]
    assert valid.valid is True
    assert valid.input == "CCO"
    assert valid.smiles == "CCO"
    assert valid.canonical_smiles is not None

    invalid = _validate_smiles_sync(["not-smiles"])[0]
    assert invalid.valid is False
    assert invalid.canonical_smiles is None

    with pytest.raises(ValueError):
        ValidateSmilesRequest()


def test_substructure_search_matches_candidates_and_rejects_invalid_query() -> None:
    """Substructure search filters by the query and refuses an invalid query SMILES."""
    result = _substructure_search_sync(
        SubstructureSearchRequest(
            query="c1ccccc1",
            candidates=[{"smiles": "c1ccccc1C"}, {"smiles": "CCO"}],
            top_k=10,
        )
    )
    assert result.success is True
    assert len(result.results) == 1
    assert result.results[0]["smiles"] == "c1ccccc1C"

    invalid = _substructure_search_sync(
        SubstructureSearchRequest(query="not-a-smiles", candidates=[])
    )
    assert invalid.success is False
    assert "invalid query SMILES" in invalid.error


def test_similarity_search_ranks_candidates_and_rejects_invalid_query() -> None:
    """Similarity search returns scored candidates and refuses an invalid query SMILES."""
    result = _similarity_search_sync(
        SimilaritySearchRequest(
            query="CCO",
            candidates=[{"smiles": "CCO"}, {"smiles": "c1ccccc1"}],
            top_k=10,
            threshold=0.0,
        )
    )
    assert result.success is True
    assert len(result.results) >= 1
    top = result.results[0]
    assert top["smiles"] == "CCO"
    assert top["similarity"] == 1.0

    invalid = _similarity_search_sync(
        SimilaritySearchRequest(query="not-a-smiles", candidates=[])
    )
    assert invalid.success is False
    assert "invalid query SMILES" in invalid.error


def test_chem_requests_accept_frontend_aliases() -> None:
    """Chem request models accept the frontend camelCase/short aliases."""
    request_obj = SmilesRequest(input="CCO")
    assert request_obj.smiles == "CCO"
