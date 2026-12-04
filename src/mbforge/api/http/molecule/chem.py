"""Chemistry read endpoints the workbench renders with.

SMILES validation, descriptors and structure images. The remaining RDKit
operations (fingerprints, similarity/substructure search, Markush parsing) are
reached through capabilities, not HTTP. All logic lives in
:mod:`mbforge.service.use_cases.chem.chem`; this router only validates requests
and delegates on a worker thread.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter

from mbforge.service.dto.chem import (
    PropertiesResponse,
    SmilesImageRequest,
    SmilesImageResponse,
    SmilesRequest,
    ValidateSmilesRequest,
    ValidateSmilesResponse,
)
from mbforge.service.use_cases.chem import chem as chem_service

router = APIRouter()


@router.post("/validate-smiles", response_model=list[ValidateSmilesResponse])
async def validate_smiles(body: ValidateSmilesRequest) -> list[ValidateSmilesResponse]:
    """Batch validate SMILES strings.

    Accepts either ``{"list": ["CCO", ...]}`` for batch validation or
    ``{"smiles": "CCO"}`` for single-item validation (legacy).
    """
    items = list(body.smiles_list) if body.smiles_list else []
    if body.smiles is not None:
        items = [body.smiles]
    return await asyncio.to_thread(chem_service.validate_smiles_sync, items)


@router.post("/properties", response_model=PropertiesResponse)
async def properties(body: SmilesRequest) -> PropertiesResponse:
    return await asyncio.to_thread(chem_service.properties_sync, body.smiles)


@router.post("/smiles-to-image", response_model=SmilesImageResponse)
async def smiles_to_image(body: SmilesImageRequest) -> SmilesImageResponse:
    """Render SMILES, including Markush wildcard atoms, to an SVG image."""
    return await asyncio.to_thread(
        chem_service.draw_smiles_sync, body.smiles, body.width, body.height
    )
