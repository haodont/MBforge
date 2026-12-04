"""Pydantic models for the chemistry router.

Schemas for SMILES validation, fingerprinting, Tanimoto similarity,
image rendering, Markush parsing, and R-group operations.
"""

from __future__ import annotations

from pydantic import AliasChoices, BaseModel, Field, model_validator


class SmilesRequest(BaseModel):
    """Request body for endpoints that operate on a single SMILES string."""

    smiles: str = Field(
        ...,
        validation_alias=AliasChoices("smiles", "input", "raw"),
        description="SMILES notation of the molecule",
    )


class SmilesImageRequest(BaseModel):
    """Request body for the SMILES-to-SVG endpoint."""

    smiles: str = Field(..., description="SMILES notation of the molecule")
    width: int = Field(360, ge=120, le=1000, description="Image width in pixels")
    height: int = Field(240, ge=120, le=1000, description="Image height in pixels")


class ValidateSmilesRequest(BaseModel):
    """Request body for batch SMILES validation.

    Accepts either ``list`` for batch validation or ``smiles`` for single-item
    legacy validation.
    """

    smiles_list: list[str] | None = Field(
        None,
        validation_alias=AliasChoices("list", "smiles_list"),
        description="Batch of SMILES strings",
    )
    smiles: str | None = Field(None, description="Single SMILES string (legacy)")

    @model_validator(mode="after")
    def _check_at_least_one(self) -> ValidateSmilesRequest:
        if not self.smiles_list and not self.smiles:
            raise ValueError("list or smiles required")
        return self


class ValidateSmilesResponse(BaseModel):
    """Response body for a single SMILES validation result."""

    input: str = Field("", description="Original SMILES input")
    valid: bool = False
    canonical_smiles: str | None = Field(None, description="Canonical SMILES if valid")
    smiles: str = Field("", description="Original SMILES input (legacy field)")
    error: str | None = None


class MoleculeProperties(BaseModel):
    """Computed molecular properties."""

    molecular_weight: float = 0.0
    logp: float = 0.0
    hbd: int = 0
    hba: int = 0
    tpsa: float = 0.0
    rotatable_bonds: int = 0
    aromatic_rings: int = 0
    formula: str = ""


class PropertiesResponse(BaseModel):
    """Response body for ``/api/v1/chem/properties``."""

    success: bool = True
    properties: MoleculeProperties | None = None
    error: str | None = None


class SmilesImageResponse(BaseModel):
    """Response body for ``/api/v1/chem/smiles-to-image``."""

    success: bool = True
    svg: str = ""
    error: str | None = None


class SubstructureSearchRequest(BaseModel):
    """Request body for ``/api/v1/chem/substructure-search``."""

    query: str = Field(..., description="Query SMILES")
    candidates: list = Field(default_factory=list, description="Candidate molecules")
    threshold: float = Field(0.5, ge=0.0, le=1.0, description="Similarity threshold")
    library_root: str | None = Field(None, description="Project root directory")
    top_k: int = Field(100, ge=1, le=1000, description="Max results")


class SubstructureSearchResponse(BaseModel):
    """Response body for ``/api/v1/chem/substructure-search``."""

    success: bool = True
    results: list = Field(default_factory=list)
    error: str | None = None


class SimilaritySearchRequest(BaseModel):
    """Request body for ``/api/v1/chem/similarity-search``."""

    query: str = Field(..., description="Query SMILES")
    candidates: list = Field(default_factory=list, description="Candidate molecules")
    library_root: str | None = Field(None, description="Project root directory")
    top_k: int = Field(100, ge=1, le=1000, description="Max results")
    threshold: float = Field(
        0.5, ge=0.0, le=1.0, description="Minimum Tanimoto similarity"
    )


class SimilaritySearchResponse(BaseModel):
    """Response body for ``/api/v1/chem/similarity-search``."""

    success: bool = True
    results: list = Field(default_factory=list)
    error: str | None = None
