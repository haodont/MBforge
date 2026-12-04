"""Stream a browser PDF upload to a staging file inside the library.

The workspace import button (``POST /api/v1/library/documents/import``) carries
file bytes the JSON capability transport cannot; this module owns the size
bound, magic check and filename sanitizing for that one route.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path

from fastapi import UploadFile

from mbforge.foundation.errors import ValidationError
from mbforge.foundation.layout import sanitize_upload_filename

#: A local PDF is evidence, not a generic attachment. This bounds a mistaken
#: directory upload without rejecting the large patents this workbench targets.
MAX_PDF_BYTES = 200 * 1024 * 1024
_CHUNK_BYTES = 1024 * 1024
_PDF_MAGIC = b"%PDF-"


async def save_pdf_upload(file: UploadFile, library_root: str) -> tuple[Path, str]:
    """Stream an upload to a temporary file and validate it as a PDF.

    Returns the staging path and the sanitized original filename. The staging
    file lives under ``{library_root}/.mbforge/uploads`` so registering it never
    crosses a filesystem boundary; the caller owns it afterwards (the store may
    move it into ``storage/{doc_id}/``, otherwise it is deleted).
    """
    filename = sanitize_upload_filename(file.filename or "")
    if not filename.lower().endswith(".pdf"):
        raise ValidationError("file must be a .pdf", detail=filename)
    destination_dir = Path(library_root) / ".mbforge" / "uploads"
    destination_dir.mkdir(parents=True, exist_ok=True)
    fd, raw_path = tempfile.mkstemp(
        prefix="pdf-upload-", suffix=".pdf", dir=destination_dir
    )
    path = Path(raw_path)
    total = 0
    try:
        with os.fdopen(fd, "wb") as handle:
            while True:
                chunk = await file.read(_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_PDF_BYTES:
                    raise ValidationError(
                        "PDF exceeds the upload limit",
                        detail=f"{MAX_PDF_BYTES // (1024 * 1024)} MB",
                    )
                if total == len(chunk) and not chunk.startswith(_PDF_MAGIC):
                    raise ValidationError("file is not a PDF", detail=filename)
                await asyncio.to_thread(handle.write, chunk)
        if total == 0:
            raise ValidationError("uploaded file is empty", detail=filename)
        return path, filename
    except BaseException:
        await asyncio.to_thread(path.unlink, missing_ok=True)
        raise
