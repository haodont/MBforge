"""Read-only structure-activity CSV export.

Registration is not an upload route here: a PDF enters the library through
``POST /api/v1/library/documents/import`` (the workspace button) or the agent's
``import_pdf`` capability, then the normal Extract -> Markdown -> Patent job
produces the readings this router exports. The two remaining reads return a
document's export status and its long-format CSV; the doc id, queue row and
evidence are the same objects every other reader uses.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from fastapi import APIRouter, Query
from fastapi.responses import Response

from mbforge.api.http._path_utils import resolve_library_root, validate_doc_id
from mbforge.foundation.errors import ConflictError, NotFoundError, ValidationError
from mbforge.service.dto.sar import SarCsvStatusResponse
from mbforge.service.use_cases.documents.library import LibraryStore
from mbforge.service.use_cases.documents.sar_export import SarCsv, build_sar_csv
from mbforge.service.use_cases.pipeline import ingest

router = APIRouter()


def _csv_response(document_file_name: str, doc_id: str, result: SarCsv) -> Response:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(document_file_name).stem).strip("._")
    filename = f"{stem or 'document'}-sar.csv"
    return Response(
        content=result.content,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-MBForge-Doc-Id": doc_id,
            "X-MBForge-Rows": str(result.row_count),
            "X-MBForge-Molecules": str(result.molecule_count),
            "X-MBForge-Unmeasured": str(result.unmeasured),
        },
    )


@router.get("/{doc_id}/status", response_model=SarCsvStatusResponse)
async def sar_csv_status(
    doc_id: str,
    library_root: str | None = Query(default=None),
) -> SarCsvStatusResponse:
    """Report whether a document is ready for CSV export or still running."""
    validate_doc_id(doc_id)
    root = str(resolve_library_root(library_root))
    document = await asyncio.to_thread(LibraryStore.get(root).load_document, doc_id)
    if document is None:
        raise NotFoundError("document not found", detail=doc_id)
    job_id = await asyncio.to_thread(ingest.current_job_id, root, doc_id)
    status = await asyncio.to_thread(ingest.fetch_doc_status, root, doc_id, job_id)
    return SarCsvStatusResponse(
        doc_id=doc_id, job_id=job_id, status=status or document.status
    )


@router.get("/{doc_id}/csv")
async def sar_csv(
    doc_id: str,
    library_root: str | None = Query(default=None),
    metric: str = Query(default="", max_length=64),
    target: str = Query(default="", max_length=128),
    include_unmeasured: bool = Query(default=False),
) -> Response:
    """Return a completed document's structure-activity CSV (read-only)."""
    validate_doc_id(doc_id)
    root = str(resolve_library_root(library_root))
    document = await asyncio.to_thread(LibraryStore.get(root).load_document, doc_id)
    if document is None:
        raise NotFoundError("document not found", detail=doc_id)
    if document.status != "ready":
        raise ConflictError(
            "document is not ready for SAR export",
            detail=document.status,
            context={"doc_id": doc_id},
        )
    try:
        result = await asyncio.to_thread(
            build_sar_csv,
            root,
            doc_id,
            metric=metric,
            target=target,
            include_unmeasured=include_unmeasured,
        )
    except ValueError as exc:
        raise ValidationError(str(exc), detail=doc_id) from exc
    return _csv_response(document.file_name, doc_id, result)


__all__ = ["router"]
