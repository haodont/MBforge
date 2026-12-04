"""LibraryStore — unified data store for the document library.

Document records live in the SQLite ``documents`` table; the source PDFs live at
``storage/{doc_id}/{file_name}``. ``doc_id`` is the first eight hex characters
of the file bytes' SHA-256, so identical content always maps to one document,
and ``file_name`` is unique, so two documents may not share a name.
"""

from __future__ import annotations

import functools
import shutil
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

from mbforge.domain.document import (
    VISIBLE_DOCUMENT_STATUSES,
    Document,
    DuplicateDocumentNameError,
)
from mbforge.foundation.errors import ConflictError, MBForgeError, NotFoundError
from mbforge.foundation.files import ensure_dir, sha256_file
from mbforge.foundation.layout import LibraryLayout, sanitize_upload_filename
from mbforge.foundation.logger import get_logger
from mbforge.service.ports import get_repositories
from mbforge.service.use_cases.documents.backup import create_backup
from mbforge.service.use_cases.documents.document_refs import (
    DOC_ID_LENGTH,
    resolve_reference,
)
from mbforge.service.use_cases.documents.family import (
    decode_keys,
    encode_keys,
    match_labels,
    merge_labels,
    probe_family_keys,
    siblings,
)

logger = get_logger("mbforge.service.use_cases.documents.library")


def _now() -> str:
    """Return the timestamp format the rest of the schema uses."""
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")


class LibraryStore:
    """Single-library data store — documents, collections, and molecules."""

    def __init__(self, library_root: str | Path) -> None:
        self._root = Path(library_root).resolve()
        self._layout = LibraryLayout(self._root)
        # ponytail: serializes registrations per library; use per-name locks if
        # import concurrency becomes a bottleneck.
        self._registration_lock = Lock()

    @classmethod
    @functools.lru_cache(maxsize=128)
    def get(cls, library_root: str | Path) -> LibraryStore:
        """Return a cached LibraryStore instance keyed by resolved absolute path."""
        return cls(library_root)

    # ── Documents ────────────────────────────────────────────────

    def add_document(self, file_path: str | Path, title: str = "") -> Document:
        """Copy an existing on-disk file into library storage and register it.

        Raises NotFoundError if file_path is missing,
        MBForgeError if file copy fails.
        """
        src = Path(file_path).resolve()
        if not src.is_file():
            raise NotFoundError("File not found", detail=str(src))
        with self._registration_lock:
            return self._register(src, src.name, title, move=False)

    def add_uploaded_file_from_path(
        self, src_path: str | Path, filename: str, title: str = ""
    ) -> Document:
        """Register a browser upload already streamed to ``src_path``.

        When the bytes are new the file is *moved* into storage, so ``src_path``
        is gone once this returns and the caller's cleanup becomes a no-op; on
        the duplicate-content path the file is left for the caller to remove.
        The content is never held in memory: the document id comes from hashing
        the streamed file.
        """
        src = Path(src_path)
        if not src.is_file():
            raise NotFoundError("Source file not found", detail=str(src))
        with self._registration_lock:
            return self._register(src, filename, title, move=True)

    def _register(
        self, src: Path, filename: str, title: str, *, move: bool
    ) -> Document:
        """Hash ``src``, store it under ``storage/{doc_id}/`` and register it.

        ``doc_id`` is the content address, so identical bytes that are already
        registered are returned as-is instead of being stored a second time.
        """
        safe_filename = sanitize_upload_filename(filename)
        digest = sha256_file(src)
        doc_id = digest[:DOC_ID_LENGTH]
        documents = get_repositories(self._root).documents
        existing = documents.get(doc_id)
        if existing is None:
            # A library created before ids were shortened stores the full
            # digest; the same bytes must still deduplicate against it.
            existing = documents.get(digest)
        if existing is not None:
            logger.info(
                "Duplicate content; returning existing document %s (id=%s)",
                existing["file_name"],
                doc_id,
            )
            return Document.from_dict(existing, self._root)

        # Report a duplicate name with the API's error before touching disk;
        # the UNIQUE(file_name) constraint remains the authoritative guard.
        self._ensure_pdf_filename_available(safe_filename)

        safe_title = title.strip() if title else Path(safe_filename).stem
        storage_subdir = self._layout.storage_dir(doc_id)
        dest = storage_subdir / safe_filename
        try:
            ensure_dir(storage_subdir)
            if move:
                shutil.move(str(src), str(dest))
            else:
                shutil.copy2(str(src), str(dest))
        except (OSError, PermissionError) as e:
            self._discard_stored_file(dest, storage_subdir)
            raise MBForgeError("Failed to store file", detail=str(e)) from e

        doc = Document(
            doc_id=doc_id,
            library_root=self._root,
            title=safe_title,
            file_name=safe_filename,
            status="pending",
            created_at=_now(),
        )
        # Probe only the page count: an xref-only read, cheap enough for the
        # import path, and the document list renders it. Text, spans and layout
        # are produced by the Extract stage.
        get_repositories(self._root).artifacts.read_pdf_page_count(doc)
        try:
            documents.insert(doc.to_dict())
        except ConflictError:
            # Lost a race on file_name: drop the copy we just stored.
            self._discard_stored_file(dest, storage_subdir)
            raise
        # Family detection is the one dedupe signal that survives a language the
        # reader cannot read, and knowing it before Extract is what lets a person
        # pick the member to parse. Native text only here: the OCR model must not
        # load on a request thread (the Extract stage re-runs this with OCR
        # allowed once the model is up).
        self.detect_family(doc_id, allow_ocr=False)
        logger.info("Document added: %s (id=%s)", safe_title, doc_id)
        return doc

    def detect_family(self, doc_id: str, *, allow_ocr: bool = False) -> dict[str, str]:
        """Record which registered document is the same invention as *doc_id*.

        Runs on the import path because a family is the one dedupe signal that
        survives a language the reader cannot read (the link is printed
        digits), and because knowing it before Extract is what lets a person
        decide which member to parse. Nothing is skipped here: the result is an
        annotation on the row (``family_keys`` for the comparison, ``family_of``
        for the display).

        Reading a scan needs the OCR model, which must not load on a request
        thread, so only a native text layer is read unless *allow_ocr* is set;
        the Extract stage calls this again with OCR allowed once the model is
        already loaded. A document that cannot be read keeps an empty key list.
        """
        repositories = get_repositories(self._root)
        pdf_path = self.resolve_file(doc_id)
        found = probe_family_keys(pdf_path, allow_ocr=allow_ocr) if pdf_path else set()
        # Union with what the row already holds: the import pass reads only a
        # native text layer, the Extract pass may read the same scan and fail,
        # and a failed read must not erase keys an earlier pass did establish.
        stored = repositories.documents.get(doc_id) or {}
        keys = decode_keys(str(stored.get("family_keys") or "")) | found
        fields = {"family_keys": encode_keys(keys)}
        repositories.documents.update_metadata(doc_id, fields)
        labels = self._relabel_family(doc_id)
        if labels:
            logger.info("Family detected for %s: %s", doc_id, labels)
        return {"family_keys": fields["family_keys"], "family_of": labels}

    def _relabel_family(self, doc_id: str) -> str:
        """Recompute ``family_of`` for *doc_id* and every row it now links to.

        The link has to be symmetric or the earlier member of a family keeps an
        empty label forever: documents arrive one at a time, so the label of a
        row that was alone when it was imported changes the moment its sibling
        lands. Every sibling is rewritten from the shared keys, which is why the
        keys are stored rather than a derived family id.

        A row with no key of its own is left alone rather than blanked: the
        import pass reads only a native text layer, so a scan whose keys are not
        known yet must not erase a label written by hand or by an earlier pass.
        """
        documents = get_repositories(self._root).documents
        rows = documents.list_rows()
        stored = documents.get(doc_id) or {}
        keys = decode_keys(str(stored.get("family_keys") or ""))
        labels = merge_labels(
            match_labels(keys, doc_id, rows), str(stored.get("family_of") or ""), rows
        )
        if not keys:
            return labels
        documents.update_metadata(doc_id, {"family_of": labels})
        for row in siblings(keys, doc_id, rows):
            other_id = str(row["doc_id"])
            other_keys = decode_keys(str(row.get("family_keys") or ""))
            if not other_keys:
                continue
            documents.update_metadata(
                other_id,
                {
                    "family_of": merge_labels(
                        match_labels(other_keys, other_id, rows),
                        str(row.get("family_of") or ""),
                        rows,
                    )
                },
            )
        return labels

    @staticmethod
    def _discard_stored_file(dest: Path, storage_subdir: Path) -> None:
        """Remove a partially stored file and its now-empty document dir."""
        if dest.exists():
            dest.unlink(missing_ok=True)
        if storage_subdir.exists() and not any(storage_subdir.iterdir()):
            storage_subdir.rmdir()

    def _ensure_pdf_filename_available(self, filename: str) -> None:
        if Path(filename).suffix.casefold() != ".pdf":
            return
        if get_repositories(self._root).documents.find_by_filename(filename):
            raise DuplicateDocumentNameError(
                f"A PDF named {filename!r} already exists in the library",
                detail=filename,
            )

    def load_document(self, doc_id: str) -> Document | None:
        """Load a Document from the registry.  ``None`` if absent."""
        row = get_repositories(self._root).documents.get(doc_id)
        return Document.from_dict(row, self._root) if row is not None else None

    def get_document(self, doc_id: str) -> Document | None:
        """Return the :class:`Document` entity for ``doc_id`` (``None`` if absent)."""
        return self.load_document(doc_id)

    def delete_documents(self, doc_ids: Sequence[str]) -> int:
        """Remove many documents: storage dirs + registry rows + derived data.

        Deletion is not backed up: the library is disposable local data, and a
        batch delete would otherwise leave one snapshot per document behind.
        Ids are de-duplicated and unknown ids are ignored; returns the number
        of ids processed.

        Every document-scoped table is cleared here, not only the ones a
        re-extract happens to overwrite: the ADR 0001 anchor index, its page
        geometry and the relation pairs that resolve it are written per
        document and never re-visited once the document is gone, so a delete
        that skipped them left rows pointing at a ``doc_id`` no longer in the
        registry.
        """
        ids = [doc_id for doc_id in dict.fromkeys(doc_ids) if doc_id]
        if not ids:
            return 0

        for doc_id in ids:
            storage_subdir = self._layout.storage_dir(doc_id)
            if storage_subdir.exists():
                shutil.rmtree(storage_subdir, ignore_errors=True)

        from mbforge.service.ports import get_repositories

        repositories = get_repositories(self._root)
        for doc_id in ids:
            repositories.database.delete_document_molecule_data(doc_id)
            # Anchors cite evidence rows that are already gone at this point, so
            # they are removed with the document rather than left dangling.
            repositories.anchors.delete_document_index(doc_id)
            # The committed analysis snapshot goes with the document; a review
            # queue clear, by contrast, leaves the committed facts intact.
            repositories.patent_analysis.delete_document_state(doc_id)
        repositories.documents.delete_many(ids)
        # A per-document delete only knows the ids it was given. Older or
        # interrupted deletes can leave rows whose document row is gone; the
        # registry is canonical, so collect that residue now instead of letting
        # it inflate anchors and molecules forever.
        reaped = repositories.database.reap_orphaned_document_data()
        if any(reaped.values()):
            logger.info("Reaped orphaned rows after deleting %s: %s", ids, reaped)
        logger.info("Documents deleted: %s", ids)
        return len(ids)

    def reap_orphaned_data(self) -> dict[str, int]:
        """Remove library rows whose ``doc_id`` is absent from the registry.

        Safe and idempotent: only unreachable residue from an older or
        interrupted delete is removed. Exposed for maintenance when the library
        already has no document rows to delete.
        """
        from mbforge.service.ports import get_repositories

        return get_repositories(self._root).database.reap_orphaned_document_data()

    def list_documents(self) -> list[Document]:
        """Return every workspace-visible document, newest first.

        ``pending`` documents are listed too: a freshly imported (or
        task-deleted) document has registered bytes but no usable results yet,
        so it shows as "待处理" instead of being hidden. See
        ``VISIBLE_DOCUMENT_STATUSES``.
        """
        rows = get_repositories(self._root).documents.list_rows(
            statuses=sorted(VISIBLE_DOCUMENT_STATUSES)
        )
        return [Document.from_dict(row, self._root) for row in rows]

    def resolve_reference(self, reference: str) -> str | None:
        """Resolve a human document reference to its canonical ``doc_id``.

        Accepts the canonical ``doc_id``, the exact file name, or the exact
        title. Returns ``None`` when nothing matches; raises ``ValidationError``
        when the reference is ambiguous.
        """
        ref = reference.strip()
        if not ref:
            return None
        rows = get_repositories(self._root).documents.list_rows()
        return resolve_reference(rows, ref)

    def search_documents(self, query: str, limit: int | None = None) -> list[Document]:
        """Case-insensitive substring search over title and file_name."""
        q = query.lower()
        matches = [
            d
            for d in self.list_documents()
            if q in d.title.lower() or q in d.file_name.lower()
        ]
        return matches[:limit] if limit is not None else matches

    def clear_pipeline_data(self, doc_id: str, *, backup: bool = True) -> None:
        """Remove pipeline outputs for ``doc_id``, restoring the pre-pipeline state.

        Used before re-ingesting a document so the rerun does not hit
        UNIQUE constraints or consume stale document Markdown, and by deleting
        a queue task to discard that attempt's results while keeping the
        original PDF (source PDF + ``documents`` row only, status back to
        ``pending``).

        ``backup=False`` skips the pre-clear snapshot for discard-style callers
        (task deletion) that do not intend to restore.
        """
        from mbforge.service.ports import get_repositories

        backup_path = (
            create_backup(self._root, doc_id, "pipeline_clear") if backup else None
        )
        get_repositories(self._root).database.delete_document_molecule_data(doc_id)

        resolver = self._layout
        paths = [
            resolver.document_md(doc_id),
            resolver.report_json(doc_id),
            resolver.patent_facts_json(doc_id),
            resolver.document_tree_json(doc_id),
        ]
        dirs = [
            resolver.crops_dir(doc_id),
            resolver.storage_dir(doc_id) / ".staging",
        ]
        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning(
                    "Failed to remove %s during pipeline cleanup: %s", path, exc
                )
        for directory in dirs:
            if directory.exists():
                try:
                    shutil.rmtree(directory, ignore_errors=True)
                except OSError as exc:
                    logger.warning(
                        "Failed to remove %s for %s: %s", directory, doc_id, exc
                    )

        self.update_document_status(doc_id, "pending")
        # Discard the committed facts with the rest of this run's outputs.
        get_repositories(self._root).patent_analysis.clear_payload(doc_id)
        logger.info("Pipeline data cleared: %s (backup=%s)", doc_id, backup_path)

    def update_document_status(self, doc_id: str, status: str) -> None:
        """Update the document status in the registry."""
        get_repositories(self._root).documents.update_status(doc_id, status)

    def update_document_metadata(self, doc_id: str, fields: dict[str, Any]) -> None:
        """Update descriptive facts (title/language/has_text_layer/family_of)."""
        get_repositories(self._root).documents.update_metadata(doc_id, fields)

    # ── File resolution ──────────────────────────────────────────

    def resolve_file(self, doc_id: str) -> str | None:
        """Resolve the original source file path for a document."""
        doc = self.load_document(doc_id)
        if doc is None:
            return None
        pdf_path = self._layout.storage_dir(doc_id) / doc.file_name
        return str(pdf_path) if pdf_path.exists() else None

    def doc_count(self) -> int:
        """Count documents visible in the workspace (``VISIBLE_DOCUMENT_STATUSES``)."""
        return get_repositories(self._root).documents.count(
            statuses=sorted(VISIBLE_DOCUMENT_STATUSES)
        )


# ── Upload transport limits ──────────────────────────────────────


class DocumentNotFoundError(MBForgeError):
    status_code = 404
    error_code = "document_not_found"


def ensure_writable_root(root: str) -> None:
    """Create the library root directory (validating writability)."""
    Path(root).mkdir(parents=True, exist_ok=True)


# ── Document artifact reads ──────────────────────────────────────


def read_document_markdown(root: str, doc_id: str) -> str:
    """Read the canonical ``document.md`` for a document."""
    p = LibraryLayout(root).document_md(doc_id)
    if not p.is_file():
        logger.error("document.md not found for %s", doc_id)
        return "document.md not found run pipeline first"
    return p.read_text(encoding="utf-8")


def read_document_report(root: str, doc_id: str) -> bytes:
    """Read the pipeline ``report.json`` for a document."""
    p = LibraryLayout(root).report_json(doc_id)
    if not p.is_file():
        raise NotFoundError(f"report.json not found for {doc_id}")
    return p.read_bytes()


def read_patent_facts(root: str, doc_id: str) -> bytes:
    """Read committed facts and observed projection status through the shared use case."""
    from mbforge.service.use_cases.documents.patent_facts import load_patent_facts

    artifact = load_patent_facts(root, doc_id)
    if artifact is None:
        raise NotFoundError(f"patent_facts.json not found for {doc_id}")
    return artifact.model_dump_json().encode("utf-8")


def resolve_document_pdf(root: str, doc_id: str) -> str:
    """Resolve the registered PDF, with a legacy ``source.pdf`` fallback."""
    store = LibraryStore.get(root)
    pdf_path = store.resolve_file(doc_id)
    if pdf_path is None:
        # Fallback for legacy/project documents stored under
        # ``storage/{doc_id}/source.pdf`` but not yet registered in the
        # unified LibraryStore DB (e.g. pre-migration patents referenced
        # by their publication number).
        legacy_pdf = LibraryLayout(root).source_pdf(doc_id)
        if legacy_pdf.is_file():
            return str(legacy_pdf)
        raise DocumentNotFoundError(
            "Document file not found", detail=f"doc_id={doc_id}"
        )
    return pdf_path


def resolve_crop_path(root: str, doc_id: str, rel_path: str) -> Path:
    """Resolve a crop artifact path safely, raising when absent."""
    target = LibraryLayout(root).crop(doc_id, rel_path)
    if not target.is_file():
        raise NotFoundError(f"crop not found: {rel_path}")
    return target
