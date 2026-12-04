"""Stage 1: Extract page layout, text and molecules in one scan.

One producer reads the PDF (:mod:`mbforge.service.pipeline.detection.extraction`):
each page is rendered once at ``moldet.detection_dpi``, MolDet runs once, and
those same boxes both mask the drawings out of Hiro-Layout's text/table
recognition (:mod:`mbforge.service.pipeline.layout.parse`) and cut the crops
MolParser reads into SMILES / E-SMILES, archiving them under the staging
directory.

The stage's own work is minting the canonical ``SourceEvidence`` rows and
persisting them. There is no intermediate branch artifact — SQL is the only
evidence store.
"""

from __future__ import annotations

from typing import Any

from mbforge.foundation.logger import get_logger
from mbforge.service.pipeline.cancellation import (
    TaskCancelledError,
    default_registry,
    make_cancel_check,
)
from mbforge.service.pipeline.run.context import PipelineContext
from mbforge.service.pipeline.stage import PipelineErrorCode, StageResult, register

logger = get_logger("mbforge.service.pipeline.stages.extract")


class StructureRecognitionError(RuntimeError):
    """Recognized drawings carry no structure at all for this document."""


def _recognition_failure(results: list[Any], candidates: list[Any]) -> str | None:
    """Return why no drawing carries a structure, or ``None`` when some do.

    A recognizer that never loaded returns an empty SMILES for every crop.
    Persisting that mints molecule evidence rows with no structure, and the
    document then looks extracted while every reading is unownable — measured
    on CN120118069A, where a ``from_pretrained`` crash (broken stderr, see
    ``molparser._flushable_stderr``) cost the model and the run still reported
    success with 0 activity-backed molecules. Recognition failure is a stage
    failure; an empty result is not a result.
    """
    if not results:
        return None
    if any(
        str(getattr(item, "canonical_smiles", "") or "").strip() for item in candidates
    ):
        return None
    return (
        f"{len(results)} drawings were detected but no structure was recognized; "
        "the molecule recognizer failed to load or returned nothing"
    )


def _molecule_stats(image_results: list[Any]) -> dict[str, Any]:
    """The molecule half of the single producer's output, as stage stats."""
    if not image_results:
        return {
            "molecule_count": 0,
            "rejected_count": 0,
            "skipped": True,
            "reason": "no molecule images detected",
            "results": [],
        }
    return {
        "molecule_count": len(image_results),
        "rejected_count": 0,
        "total_candidates": len(image_results),
        "results": image_results,
    }


@register
class ExtractStage:
    name = "extract"
    needs_pages = True
    """Stage 1: Extract page layout, text and molecules."""

    def execute(self, ctx: PipelineContext) -> StageResult:
        """Extract layout regions, text and molecules from the PDF.

        Writes:
            ctx.extracted: ExtractedDocument
            ctx.molecule_stats: dict
            ctx.source_evidence_count: number of persisted evidence rows
            ctx.candidates: list[Molecule] — always empty; candidates are
                rebuilt from SQL at Markdown/Patent.
        """
        try:
            from mbforge.foundation.config import load_global_config
            from mbforge.service.pipeline.artifacts.evidence_join import (
                _candidates_from_evidence,
                mint_evidence,
                page_frames_from_pdf,
            )
            from mbforge.service.pipeline.detection.drawing_labels import (
                resolve_drawing_labels,
            )
            from mbforge.service.pipeline.detection.structure_role import (
                classify_structure_role,
            )
            from mbforge.service.pipeline.extract.anchors import (
                build_label_anchors,
                build_page_geometry,
            )
            from mbforge.service.pipeline.extract.text import extract_document
            from mbforge.service.ports import get_repositories

            layout_config = load_global_config().layout

            # One producer, one render and one MolDet scan per page: the same
            # boxes mask the drawings out of text/table recognition and cut the
            # crops MolParser reads, so a [MOL:n] token and the molecule it
            # names can never come from two different detections.
            ctx.extracted, image_results = extract_document(
                str(ctx.pdf_path),
                doc_id=ctx.doc_id,
                library_root=str(ctx.library_root),
                layout_config=layout_config.model_dump(),
                cancel_check=make_cancel_check(default_registry, ctx.task_id),
                staging_dir=(
                    str(ctx.staging_dir) if ctx.staging_dir is not None else None
                ),
            )
            molecule_stats = _molecule_stats(image_results)

            ctx.molecule_stats = molecule_stats
            ctx.candidates = []

            frames = page_frames_from_pdf(ctx.pdf_path)
            resolve_drawing_labels(
                list(molecule_stats.get("results", [])),
                list(ctx.extracted.pages),
                {frame.page: frame.height for frame in frames},
            )

            evidence = mint_evidence(
                ctx.extracted,
                frames,
                list(molecule_stats.get("results", [])),
                doc_id=ctx.doc_id,
                library_root=ctx.library_root,
                staging_dir=ctx.staging_dir,
            )
            candidates = _candidates_from_evidence(
                list(molecule_stats.get("results", [])), evidence
            )
            for candidate in candidates:
                classify_structure_role(candidate)

            failure = _recognition_failure(
                list(molecule_stats.get("results", [])), candidates
            )
            if failure is not None:
                raise StructureRecognitionError(failure)

            repositories = get_repositories(ctx.library_root)
            ctx.source_evidence_count = repositories.evidence.persist(evidence)
            from mbforge.service.pipeline.persist.table_cells import (
                persist_table_cells,
            )

            table_cell_count, table_cell_review_count = persist_table_cells(
                repositories, ctx.extracted, ctx.doc_id
            )
            from mbforge.service.pipeline.artifacts.candidate_cache import (
                save_candidate_cache,
            )

            save_candidate_cache(ctx.staging_dir, ctx.doc_id, evidence, candidates)
            # ADR 0001: persist the printed-designation anchor index beside the
            # evidence it cites, so association becomes a lookup instead of an
            # in-memory rebuild. Derived from the same evidence rows, so each
            # anchor already carries its evidence_id and geometry.
            anchors = build_label_anchors(evidence, doc_id=ctx.doc_id)
            geometry = build_page_geometry(ctx.doc_id, frames)
            anchor_count = repositories.anchors.persist(ctx.doc_id, anchors, geometry)
            # Concrete structures have to reach ``molecules`` here: nothing later
            # does it. The Patent stage only re-persists candidates it can prove
            # an activity belongs to, so a molecule without a reading (or whose
            # reading is still unbound) used to exist on disk as a crop and in
            # no table at all — the library reported 0 molecules for documents
            # that recognized thousands.
            from mbforge.service.pipeline.persist.molecules import (
                persist_molecule_candidates,
            )

            persist_molecule_candidates(
                ctx.library_root,
                ctx.doc_id,
                [
                    c
                    for c in candidates
                    if c.properties.get("structure_role") == "complete"
                ],
            )

            # Descriptive facts the workbench shows as tags: the front page's
            # text layer and language. A scan's language comes from its
            # publication jurisdiction, not from OCR of the scanned page.
            from mbforge.service.use_cases.documents.front_page import (
                probe_front_page,
            )
            from mbforge.service.use_cases.documents.library import LibraryStore

            store = LibraryStore.get(ctx.library_root)
            document = store.load_document(ctx.doc_id)
            reference = (document.title or document.file_name) if document else ""
            store.update_document_metadata(
                ctx.doc_id,
                probe_front_page(
                    ctx.pdf_path,
                    reference=reference,
                    body_text=ctx.extracted.raw_text,
                ),
            )
            # Family detection, second pass: the import path read only a native
            # text layer, and a scanned member (TW/KR/CN are scans) has none. The
            # model is loaded by now, so the scanned pages can be read too.
            store.detect_family(ctx.doc_id, allow_ocr=True)

            molecule_count = molecule_stats.get("molecule_count", 0)
            logger.info(
                "Extracted %d pages (%d chars, %d molecules, %d evidence rows, "
                "%d anchors) from %s",
                ctx.extracted.page_count,
                len(ctx.extracted.raw_text),
                molecule_count,
                ctx.source_evidence_count,
                anchor_count,
                ctx.doc_id,
            )

            warning = ""
            if molecule_stats.get("skipped"):
                warning = (
                    "molecule extraction skipped: "
                    f"{molecule_stats.get('reason', 'unknown reason')}"
                )

            return StageResult(
                stage="extract",
                status="success",
                message=(
                    f"Extracted {ctx.extracted.page_count} pages "
                    f"({len(ctx.extracted.raw_text)} chars, "
                    f"{molecule_count} molecules, "
                    f"{ctx.source_evidence_count} evidence rows)"
                ),
                warnings=[warning] if warning else [],
                context={
                    "page_count": ctx.extracted.page_count,
                    "parser": ctx.extracted.parser,
                    "title": ctx.extracted.title,
                    "ocr": ctx.extracted.ocr_stats,
                    "molecule_count": molecule_count,
                    "rejected_count": molecule_stats.get("rejected_count", 0),
                    "skipped": molecule_stats.get("skipped", False),
                    "source_evidence_count": ctx.source_evidence_count,
                    "table_cell_count": table_cell_count,
                    "table_cell_review_count": table_cell_review_count,
                    "label_anchor_count": anchor_count,
                    "tool_stats": molecule_stats.get("tool_stats", {}),
                },
            )

        except TaskCancelledError:
            # Cooperative cancellation aborts the pipeline with its own
            # error code; never report it as a PDF parse failure.
            raise
        except Exception as e:
            logger.exception("Text extraction failed for %s: %s", ctx.doc_id, e)
            from mbforge.service.pipeline.layout.parse import LayoutUnavailableError

            if isinstance(e, StructureRecognitionError):
                error_code = PipelineErrorCode.MOLECULE_RECOGNITION_UNAVAILABLE
                message_prefix = "Molecule recognition unavailable"
            elif isinstance(e, LayoutUnavailableError):
                error_code = PipelineErrorCode.LAYOUT_UNAVAILABLE
                message_prefix = "Layout detection unavailable"
            else:
                error_code = PipelineErrorCode.PDF_PARSE_ERROR
                message_prefix = "Text extraction failed"
            return StageResult(
                stage="extract",
                status="error",
                message=f"{message_prefix}: {e}",
                error_code=error_code,
                recoverable=False,
                context={"exception_type": type(e).__name__, "detail": str(e)},
            )


__all__ = ["ExtractStage"]
