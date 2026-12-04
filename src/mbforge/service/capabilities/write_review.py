"""The human review decision, recorded from the conversation.

``propose_review`` files a suggestion and ``assign_attributions`` writes the
agent's own adjudication; this is the third path — a person confirming or
rejecting a queue item. The agent asks, the person answers, and only then does
a call land here. Every decision still runs through the same per-kind handler
the review center used, so a confirmed correction writes the SMILES and a
confirmed proposal applies its payload.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from mbforge.service.capabilities.read_review import REVIEW_KINDS
from mbforge.service.capabilities.registry import (
    DOC_ID_DESCRIPTION,
    Capability,
    CapabilityContext,
    CapabilityResult,
    register,
)
from mbforge.service.use_cases.documents.document_refs import is_full_doc_id
from mbforge.service.use_cases.documents.library import LibraryStore
from mbforge.service.use_cases.review_queue import decide_filtered, decide_items


class ReviewDecisionTarget(BaseModel):
    """One queue item, addressed the way ``list_review_queue`` returns it."""

    kind: str = Field(..., max_length=48, description="The item's review kind.")
    item_id: str = Field(..., min_length=1, max_length=128)
    choice: str | None = Field(
        None,
        max_length=500,
        description=(
            "The reviewer's pick where the item offers one: the compound "
            "identifier for ambiguous_label, the SMILES for smiles_correction, "
            "a candidate mol_id for designation_unbound. Omit to accept the "
            "item's own suggestion."
        ),
    )


class ReviewDecisionScope(BaseModel):
    """Decide every pending item the filter matches, resolved server-side."""

    kind: str | None = Field(None, max_length=48)
    doc_id: str | None = Field(None, max_length=128, description=DOC_ID_DESCRIPTION)
    target_kind: str | None = Field(
        None,
        max_length=48,
        description=(
            "Narrows ai_review proposals by what they point at; 'evidence' "
            "selects the text-level proposals."
        ),
    )
    limit: int = Field(200, ge=1, le=500)

    @model_validator(mode="after")
    def _narrowed(self) -> ReviewDecisionScope:
        if not (self.kind or self.doc_id or self.target_kind):
            raise ValueError(
                "a scope needs kind, doc_id or target_kind; an unnarrowed "
                "batch would decide the whole queue"
            )
        return self


class DecideReviewInput(BaseModel):
    action: Literal["confirm", "reject"] = Field(
        ..., description="What the person decided."
    )
    reason: str = Field(
        "",
        max_length=500,
        description="The person's rationale, kept in the decision audit trail.",
    )
    items: list[ReviewDecisionTarget] | None = Field(
        None,
        max_length=500,
        description="The exact items the person decided. Mutually exclusive with scope.",
    )
    scope: ReviewDecisionScope | None = Field(
        None,
        description=(
            "Decide every pending item matching this filter instead of naming "
            "items. Mutually exclusive with items."
        ),
    )

    @model_validator(mode="after")
    def _one_mode(self) -> DecideReviewInput:
        if (self.items is None) == (self.scope is None):
            raise ValueError("pass exactly one of items or scope")
        if self.items is not None and not self.items:
            raise ValueError("items must not be empty")
        for item in self.items or []:
            if item.kind not in REVIEW_KINDS:
                raise ValueError(f"unknown review kind: {item.kind}")
        if (
            self.scope is not None
            and self.scope.kind is not None
            and self.scope.kind not in REVIEW_KINDS
        ):
            raise ValueError(f"unknown review kind: {self.scope.kind}")
        return self


class ReviewDecisionOutcome(BaseModel):
    kind: str
    item_id: str
    status: str | None = None
    applied: bool = False
    error: str | None = None


class DecideReviewOutput(BaseModel):
    action: str
    updated: int
    skipped: int
    results: list[ReviewDecisionOutcome] = Field(default_factory=list)


async def _resolved_scope_doc_id(root: str, reference: str | None) -> str | None:
    if not reference or is_full_doc_id(reference):
        return reference
    store = LibraryStore.get(root)
    return await asyncio.to_thread(store.resolve_reference, reference)


async def decide_review(
    context: CapabilityContext, request: DecideReviewInput
) -> CapabilityResult:
    root = context.library_root
    scope = request.scope
    if scope is not None:
        doc_id = await _resolved_scope_doc_id(root, scope.doc_id)
        decision = await asyncio.to_thread(
            decide_filtered,
            root,
            kind=scope.kind,
            doc_id=doc_id,
            target_kind=scope.target_kind,
            action=request.action,
            reason=request.reason,
            limit=scope.limit,
        )
    else:
        rows = [
            SimpleNamespace(kind=item.kind, id=item.item_id, choice=item.choice)
            for item in request.items or []
        ]
        decision = await asyncio.to_thread(
            decide_items, root, request.action, request.reason, rows
        )
    return CapabilityResult(
        data=DecideReviewOutput(
            action=request.action,
            updated=decision.updated,
            skipped=decision.skipped,
            results=[
                ReviewDecisionOutcome(
                    kind=str(row.get("kind") or ""),
                    item_id=str(row.get("id") or ""),
                    status=row.get("status"),
                    applied=bool(row.get("applied")),
                    error=row.get("error"),
                )
                for row in decision.results
            ],
        )
    )


register(
    Capability(
        name="decide_review",
        description=(
            "Record a HUMAN confirm/reject on review-queue items. Never call "
            "this on your own judgement: ask the person, wait for their answer, "
            "and pass their rationale as reason. Name the items they decided, "
            "or use scope to decide every pending item of one kind/document. "
            "A confirmed item applies its effect (a structure correction writes "
            "the SMILES, a proposal applies its payload, an unbound reading "
            "binds the chosen candidate); a rejected one does not. Items that "
            "cannot be decided are reported in results with an error instead "
            "of failing the batch."
        ),
        input_model=DecideReviewInput,
        output_model=DecideReviewOutput,
        mutating=True,
        handler=decide_review,
    )
)
