"""Stage 2: Final Markdown generation from the SQL source evidence.

The durable ``document.md`` is written here after Extract has persisted the SQL
evidence.
"""

from mbforge.foundation.layout import LibraryLayout
from mbforge.foundation.logger import get_logger
from mbforge.service.pipeline.run.context import PipelineContext
from mbforge.service.pipeline.stage import PipelineErrorCode, StageResult, register

logger = get_logger("mbforge.service.pipeline.stages.markdown")


@register(after="extract")
class MarkdownStage:
    name = "markdown"
    needs_pages = True

    def execute(self, ctx: PipelineContext) -> StageResult:
        """Publish the final Markdown from the SQL evidence.

        Reads:
            SQL-backed source evidence for ``ctx.doc_id``

        Writes:
            ``storage/{doc_id}/document.md``
        """
        from mbforge.service.pipeline.artifacts.hydration import (
            hydrate_context_from_evidence,
        )

        try:
            hydrate_context_from_evidence(ctx)
        except ValueError as exc:
            logger.error(
                "Markdown stage run without valid SQL source evidence for %s: %s",
                ctx.doc_id,
                exc,
            )
            return StageResult(
                stage="markdown",
                status="error",
                message=f"Missing valid SQL source evidence: {exc}",
                error_code=PipelineErrorCode.MISSING_CONTEXT,
                recoverable=False,
            )
        if ctx.extracted is None:
            return StageResult(
                stage="markdown",
                status="error",
                message="Missing extracted document",
                error_code=PipelineErrorCode.MISSING_CONTEXT,
                recoverable=False,
            )

        logger.info("Writing markdown for %s", ctx.doc_id)
        layout = LibraryLayout(ctx.library_root)

        from mbforge.service.pipeline.artifacts.evidence_join import (
            page_frames_from_pdf,
        )
        from mbforge.service.pipeline.markdown.esmiles_insert import (
            insert_esmiles_blocks,
        )

        try:
            page_frames = page_frames_from_pdf(ctx.pdf_path)
        except Exception as exc:  # noqa: BLE001 - stitching is a display projection
            logger.warning("Page frames unavailable for table stitching: %s", exc)
            page_frames = None
        document_md_path = layout.document_md(ctx.doc_id)
        insert_esmiles_blocks(
            ctx.document_evidence,
            str(document_md_path),
            candidates=ctx.candidates,
            pages=ctx.extracted.pages,
            doc_id=ctx.doc_id,
            title=ctx.doc_id,
            page_frames=page_frames,
        )
        ctx.document_md_path = document_md_path

        return StageResult(
            stage="markdown",
            status="success",
            message=f"Generated Markdown with {len(ctx.extracted.pages)} pages",
            context={
                "page_count": len(ctx.extracted.pages),
                "markdown_path": str(document_md_path),
            },
        )
