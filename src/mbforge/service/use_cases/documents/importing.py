"""One import path for a PDF: register it, then queue its first run.

The browser upload route and the agent's path-based ``import_pdf`` capability
both end here, so the content-addressed registration and the
``ingest.auto_enqueue_on_import`` decision have exactly one implementation.
The two entry functions differ only in where the bytes already are: a library
path (copied) or a streamed upload (moved into storage).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from mbforge.domain.document import Document
from mbforge.service.use_cases.documents.library import LibraryStore
from mbforge.service.use_cases.pipeline import ingest


@dataclass(frozen=True)
class ImportedDocument:
    """The document an import registered, plus the job it started."""

    doc_id: str
    title: str
    file_name: str
    status: str
    job_id: str | None


async def import_library_path(
    library_root: str, path: str | Path, title: str = ""
) -> ImportedDocument:
    """Copy a PDF that already lives inside the library and queue its run."""
    store = LibraryStore.get(library_root)
    document = await asyncio.to_thread(store.add_document, path, title)
    return await _enqueue_imported(library_root, document)


async def import_uploaded_file(
    library_root: str,
    src_path: str | Path,
    filename: str,
    title: str = "",
) -> ImportedDocument:
    """Register a browser upload already streamed to ``src_path`` and queue it."""
    store = LibraryStore.get(library_root)
    document = await asyncio.to_thread(
        store.add_uploaded_file_from_path, src_path, filename, title
    )
    return await _enqueue_imported(library_root, document)


async def _enqueue_imported(library_root: str, document: Document) -> ImportedDocument:
    enqueued = await ingest.auto_enqueue_on_import(library_root, document.doc_id)
    return ImportedDocument(
        doc_id=document.doc_id,
        title=document.title,
        file_name=document.file_name,
        status=document.status,
        job_id=enqueued.job_id if enqueued is not None else None,
    )
