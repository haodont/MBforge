"""Pydantic models for the unified human-review queue.

Schemas for listing review items, submitting confirm/reject decisions,
and surfacing per-entity review history across detection and activity sources.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ReviewKind = Literal[
    "low_conf_molecule",
    "review_required",
    "unparsable_smiles",
    "missing_evidence",
    "ambiguous_label",
    "smiles_correction",
    "ai_review",
    "designation_unbound",
    "table_cell_ocr",
]
ReviewAction = Literal["confirm", "reject", "reopen"]


class ReviewDecisionRequest(BaseModel):
    """One human confirm/reject submitted from the review center."""

    kind: ReviewKind
    item_id: str = Field(..., min_length=1, max_length=128)
    action: Literal["confirm", "reject"]
    reason: str = Field("", max_length=500)
    choice: str | None = Field(
        None,
        max_length=500,
        description=(
            "The reviewer's pick where the item offers one: the compound "
            "identifier for ambiguous_label, the SMILES for smiles_correction, "
            "a candidate mol_id for designation_unbound."
        ),
    )


class ReviewNecessity(BaseModel):
    """Why a queue item exists, framed by its effect on SAR output.

    ``blocking`` means an SAR row/link stays missing or wrong until a person
    decides; ``quality`` means the decision can correct an existing SAR fact;
    ``record_only`` means the decision does not mechanically change SAR data.
    """

    level: Literal["blocking", "quality", "record_only"]
    reason: str
    sar_effect: Literal[
        "missing_structure_activity_pair",
        "missing_or_wrong_pair",
        "possible_wrong_pair",
        "missing_structure",
        "no_direct_change",
    ]


class ReviewQueueItem(BaseModel):
    id: str
    kind: str
    doc_id: str | None = None
    page: int | None = None
    bbox: list[float | None] | None = None
    crop_relpath: str | None = None
    smiles: str | None = None
    name: str | None = None
    confidence: float | None = None
    reasons: list[str] = Field(default_factory=list)
    context_text: str | None = None
    status: str = "pending"
    payload: dict = Field(default_factory=dict)
    necessity: ReviewNecessity | None = None
    created_at: str | None = None
    resolved_at: str | None = None


class ReviewQueueResponse(BaseModel):
    items: list[ReviewQueueItem] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 50


class ReviewStatsItem(BaseModel):
    kind: str
    status: str
    count: int


class ReviewStatsResponse(BaseModel):
    items: list[ReviewStatsItem] = Field(default_factory=list)
    pending: int = 0


class ReviewDecisionResponse(BaseModel):
    updated: int = 0
    skipped: int = 0
    results: list[dict] = Field(default_factory=list)


class ReviewHistoryResponse(BaseModel):
    entity_type: str
    entity_id: str
    history: list[dict] = Field(default_factory=list)
