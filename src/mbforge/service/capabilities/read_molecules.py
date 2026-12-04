"""Read-only molecule search capability exposed to agents.

Split from ``capabilities.read`` by responsibility.
"""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from pydantic import BaseModel, Field

from mbforge.service.capabilities.registry import (
    DOC_ID_DESCRIPTION,
    Capability,
    CapabilityContext,
    CapabilityResult,
    register,
)
from mbforge.service.ports import get_repositories
from mbforge.service.use_cases.molecule.queries import (
    resolve_search_mode,
    search_molecules,
)


class SearchMoleculesInput(BaseModel):
    query: str = Field(
        "",
        max_length=512,
        description=(
            "Text, SMILES, or SMARTS depending on mode; mode=auto detects a "
            "parseable structure query. Leave empty to list molecules without "
            "a text/structure filter — combine with has_activity to answer "
            '"which molecules here carry a reading".'
        ),
    )
    mode: Literal["auto", "text", "substructure", "similarity"] = Field(
        "auto",
        description=(
            "auto chooses text for words and substructure for SMILES/SMARTS; "
            "the other values force one search path. Ignored when query is "
            "empty (the listing path runs instead)."
        ),
    )
    doc_id: str = Field("", max_length=128, description=DOC_ID_DESCRIPTION)
    has_activity: Literal["all", "present", "missing"] = Field(
        "all",
        description=(
            "Restrict by whether the molecule owns an attributed reading: "
            "present, missing, or all. Applies to both the listing and the "
            "search path."
        ),
    )
    offset: int = Field(0, ge=0, description="Number of matches to skip.")
    limit: int = Field(10, ge=1, le=50, description="Maximum molecule hits to return.")
    similarity_threshold: float = Field(
        0.5,
        ge=0.0,
        le=1.0,
        description=(
            "Minimum similarity when the resolved mode is similarity; set 0 to "
            "list every scored candidate."
        ),
    )


class MoleculeReading(BaseModel):
    """One attributed reading attached to a hit, from the canonical rows.

    This is a convenience projection beside the hit, never a replacement for
    ``query_activities``: each value carries the measurement id so a caller can
    re-read it (or explain an unattributed one) through that capability.
    """

    measurement_id: str
    metric: str = ""
    value: float | None = None
    unit: str = ""
    operator: str = ""
    value_text: str = ""
    qualitative_label: str = ""
    target: str = ""
    page: int | None = None
    attribution_method: str = ""
    attribution_review_status: str = ""


class MoleculeHit(BaseModel):
    """One molecule library row, deduplicated.

    ``mol_id`` is the canonical SMILES by pipeline convention, so it is never a
    second copy of ``canonical_smiles``; ``esmiles`` is only included when the
    recognizer kept an extension form that differs from the canonical one.
    ``readings`` carries the molecule's attributed measurements so a hit is
    actionable without a second per-molecule lookup; ``query_activities``
    remains the authoritative dataset.
    """

    mol_id: str
    canonical_smiles: str
    esmiles: str = ""
    name: str = ""
    review_status: str = "pending"
    source_doc: str | None = None
    similarity: float | None = None
    readings: list[MoleculeReading] = Field(default_factory=list)


class SearchMoleculesOutput(BaseModel):
    """The search decision plus the page of hits.

    ``resolved_mode`` is what ``auto`` actually ran. ``threshold_applied`` is
    the only case in which ``similarity_threshold`` filtered anything: an empty
    page with it false means the query matched nothing, and with it true the
    near-misses were dropped — re-run with ``similarity_threshold=0.0`` to list
    every scored candidate with its ``similarity``.
    """

    query: str
    requested_mode: Literal["auto", "text", "substructure", "similarity"]
    resolved_mode: Literal["text", "substructure", "similarity"]
    doc_id: str = ""
    similarity_threshold: float
    threshold_applied: bool
    total: int | None = Field(
        None,
        description=(
            "Unpaginated match count when the listing path ran (empty query); "
            "null for a text/structure search. Use it instead of paging offsets "
            "to discover how many molecules match."
        ),
    )
    items: list[MoleculeHit] = Field(default_factory=list)


def _molecule_hit(row: dict[str, Any], readings: list[dict[str, Any]]) -> MoleculeHit:
    """Project one molecule row onto the deduplicated hit contract."""
    canonical = str(row.get("canonical_smiles") or row.get("smiles") or "")
    mol_id = str(row.get("mol_id") or canonical)
    esmiles = str(row.get("esmiles") or "")
    similarity = row.get("similarity")
    return MoleculeHit(
        mol_id=mol_id,
        canonical_smiles=canonical,
        esmiles=esmiles if esmiles and esmiles != canonical else "",
        name=str(row.get("name") or ""),
        review_status=str(row.get("review_status") or "pending"),
        source_doc=row.get("source_doc") or None,
        similarity=float(similarity) if similarity is not None else None,
        readings=[_molecule_reading(item) for item in readings],
    )


def _molecule_reading(row: dict[str, Any]) -> MoleculeReading:
    """Project one attributed measurement row onto the reading summary."""
    value = row.get("canonical_value")
    return MoleculeReading(
        measurement_id=str(row.get("measurement_id") or ""),
        metric=str(row.get("metric") or ""),
        value=float(value) if isinstance(value, (int, float)) else None,
        unit=str(row.get("canonical_unit") or ""),
        operator=str(row.get("operator") or ""),
        value_text=str(row.get("value_text") or ""),
        qualitative_label=str(row.get("qualitative_label") or ""),
        target=str(row.get("target") or ""),
        page=row.get("page_num"),
        attribution_method=str(row.get("attribution_method") or ""),
        attribution_review_status=str(row.get("attribution_review_status") or ""),
    )


def _list_molecules(
    library_root: str,
    request: SearchMoleculesInput,
) -> tuple[list[dict[str, Any]], bool, int]:
    """List molecules without a text/structure filter (empty query path).

    Reads through the same ``list_page`` query the workbench uses, so the
    ``has_activity`` filter and the document scope behave identically there.
    Returns the page of rows, whether another page exists, and the unpaginated
    total so a caller never pages just to count.
    """
    from mbforge.contracts.molecule import MoleculeListRequest

    page = request.offset // request.limit + 1
    window = request.offset % request.limit
    # Ask for enough ids from the requested offset to cover this page plus one
    # row, because the offset may fall inside a listed page.
    listed = get_repositories(library_root).molecules.list_page(
        MoleculeListRequest(
            library_root=library_root,
            page=page,
            page_size=min(request.limit + window + 1, 10_000),
            source_doc=request.doc_id,
            activity_presence=request.has_activity,
        )
    )
    rows = listed.get("rows", [])[window : window + request.limit + 1]
    return (
        rows[: request.limit],
        len(rows) > request.limit,
        int(listed.get("total") or 0),
    )


async def search_molecules_capability(
    context: CapabilityContext, request: SearchMoleculesInput
) -> CapabilityResult:
    total: int | None = None
    if not request.query.strip():
        rows, has_more, total = await asyncio.to_thread(
            _list_molecules, context.library_root, request
        )
        resolved = "text"
    else:
        resolved = resolve_search_mode(request.query, request.mode)
        rows = await asyncio.to_thread(
            search_molecules,
            context.library_root,
            request.query,
            request.offset + request.limit + 1,
            resolved,
            request.similarity_threshold,
            doc_id=request.doc_id,
        )
        rows = rows[request.offset : request.offset + request.limit]
        has_more = False

    page = rows[: request.limit]
    readings_by_mol = await asyncio.to_thread(
        get_repositories(context.library_root).measurements.measurements_for_molecules,
        [str(row.get("mol_id") or "") for row in page],
    )
    if request.has_activity != "all":
        wanted = request.has_activity == "present"
        page = [
            row
            for row in page
            if bool(readings_by_mol.get(str(row.get("mol_id") or ""))) == wanted
        ]

    next_offset = request.offset + request.limit if has_more else None
    return CapabilityResult(
        data=SearchMoleculesOutput(
            query=request.query,
            requested_mode=request.mode,
            resolved_mode=resolved,
            doc_id=request.doc_id,
            similarity_threshold=request.similarity_threshold,
            threshold_applied=resolved == "similarity"
            and request.similarity_threshold > 0,
            total=total,
            items=[
                _molecule_hit(
                    row, readings_by_mol.get(str(row.get("mol_id") or ""), [])
                )
                for row in page
            ],
        ),
        truncated=next_offset is not None,
        next_offset=next_offset,
    )


register(
    Capability(
        name="search_molecules",
        description=(
            "Search the molecule library by text, substructure or similarity, "
            "optionally scoped to one document — or leave query empty to list "
            "molecules without a filter. Every hit carries its attributed "
            'readings inline, so "which molecules here carry an activity" is '
            "one call (query empty, has_activity=present) instead of one lookup "
            "per molecule. The response echoes resolved_mode — what mode=auto "
            "actually ran (a parseable SMILES takes the substructure path, "
            "never similarity) — and threshold_applied says whether "
            "similarity_threshold filtered anything, so an empty page is "
            "distinguishable from a threshold cut. The empty-query listing also "
            "returns the unpaginated total, so never page offsets just to count "
            "molecules. Readings here are a projection for convenience; "
            "query_activities remains the authoritative activity dataset."
        ),
        input_model=SearchMoleculesInput,
        output_model=SearchMoleculesOutput,
        mutating=False,
        handler=search_molecules_capability,
    )
)
