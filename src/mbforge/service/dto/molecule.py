"""Pydantic models for the molecule catalog API.

Request and response schemas for searching, filtering, creating, updating,
and bulk-managing molecules in the MBForge library.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

# ---- Request models ----


class MoleculeGetRequest(BaseModel):
    library_root: str = Field(..., description="Project root directory")
    mol_id: str = Field(..., description="Molecule ID")


# ---- Response models ----


class MoleculeListResponse(BaseModel):
    success: bool = True
    items: list[dict] = []
    total: int = 0
    matching_ids: list[str] = []
    source_types: list[str] = []
    source_docs: list[str] = []
    # Set when matching_ids was truncated to avoid pulling 100k+ ids
    # into a single list response. UI should fall back to per-page
    # selection when this is true.
    truncated: bool = False


class MoleculeGetResponse(BaseModel):
    success: bool = True
    molecule: dict | None = None


class MoleculeLocationBBox(BaseModel):
    x0: float | None = None
    y0: float | None = None
    x1: float | None = None
    y1: float | None = None


class MoleculeLocationMatch(BaseModel):
    mol_id: str | None = None
    canonical_smiles: str = ""
    name: str = ""
    confidence: float | None = None
    page: int
    bbox: MoleculeLocationBBox | None = None
    crop_url: str | None = None


class MoleculeByLocationResponse(BaseModel):
    success: bool = True
    matches: list[MoleculeLocationMatch] = Field(default_factory=list)


class MoleculeCorrectionsResponse(BaseModel):
    success: bool = True
    corrections: list[dict] = Field(default_factory=list)
