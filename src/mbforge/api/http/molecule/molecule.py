"""Molecule library read endpoints.

The workbench lists and inspects stored molecules; creating, correcting and
deleting them are capabilities (``promote_structure``, ``decide_review``). All
endpoints resolve ``library_root`` from the request body or the stored default
and delegate to :mod:`mbforge.service.use_cases.molecule.queries`.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Query

from mbforge.api.http._path_utils import resolve_library_root
from mbforge.contracts.molecule import MoleculeListRequest
from mbforge.service.dto.molecule import (
    MoleculeByLocationResponse,
    MoleculeCorrectionsResponse,
    MoleculeGetRequest,
    MoleculeGetResponse,
    MoleculeListResponse,
)
from mbforge.service.use_cases.molecule.queries import (
    get_molecule,
    list_molecule_corrections,
    list_molecules_sync,
    molecules_by_location,
)

router = APIRouter()


def _root(library_root: str | None) -> str:
    """Single library-root resolution point for this router."""
    return str(resolve_library_root(library_root))


@router.post("/list")
async def mol_list(body: MoleculeListRequest) -> MoleculeListResponse:
    return await asyncio.to_thread(list_molecules_sync, _root(body.library_root), body)


@router.get("/by-location", response_model=MoleculeByLocationResponse)
async def mol_by_location(
    doc_id: str,
    page: int = Query(..., ge=1),
    x0: float = Query(...),
    y0: float = Query(...),
    x1: float = Query(...),
    y1: float = Query(...),
    library_root: str | None = Query(default=None),
) -> MoleculeByLocationResponse:
    """Find molecule evidence overlapping a document location."""
    matches = await asyncio.to_thread(
        molecules_by_location, _root(library_root), doc_id, page, (x0, x1, y0, y1)
    )
    return MoleculeByLocationResponse(matches=matches)


@router.post("/get")
async def mol_get(body: MoleculeGetRequest) -> MoleculeGetResponse:
    molecule = await asyncio.to_thread(
        get_molecule, _root(body.library_root), body.mol_id
    )
    return MoleculeGetResponse(molecule=molecule)


@router.get("/{mol_id}/corrections", response_model=MoleculeCorrectionsResponse)
async def mol_corrections(
    mol_id: str, library_root: str | None = Query(default=None)
) -> MoleculeCorrectionsResponse:
    """Return append-only manual corrections for a molecule."""
    corrections = await asyncio.to_thread(
        list_molecule_corrections, _root(library_root), mol_id
    )
    return MoleculeCorrectionsResponse(corrections=corrections)
