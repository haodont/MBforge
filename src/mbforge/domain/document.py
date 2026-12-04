"""Per-document entity: one library document as a simple record.

Every imported PDF is modeled as a :class:`Document`. The class holds the
document identity (``doc_id`` + ``library_root``) and the record fields
(title, file_name, page_count, status, created_at) as plain attributes.

The record serializes to and from plain dicts (the ``documents`` table row
shape). Persistence lives in :mod:`mbforge.db.document_records` and the PDF
page-count probe in :mod:`mbforge.db.pdf_probe`; artifact path resolution
belongs to :class:`~mbforge.foundation.layout.LibraryLayout`.
"""

from __future__ import annotations

from pathlib import Path

from mbforge.foundation.errors import ConflictError

#: Statuses at which a document is shown in the workspace.
#:
#: ``pending`` means the bytes are registered but no usable results exist yet
#: (freshly imported, or reset by deleting its queue task): it is shown as
#: "待处理" so an import is visible immediately, with the queue layering the
#: live "processing" state on top. ``extracted`` means Extract + Markdown
#: completed and the document is readable, but Patent analysis has not run yet;
#: ``ready`` means Patent analysis produced its facts too; ``error`` means a run
#: failed.
VISIBLE_DOCUMENT_STATUSES: frozenset[str] = frozenset(
    {"pending", "extracted", "ready", "error"}
)


class Document:
    """A single library document -- plain record fields plus JSON codec."""

    def __init__(
        self,
        doc_id: str,
        library_root: str | Path,
        *,
        title: str = "",
        file_name: str = "",
        page_count: int = 0,
        status: str = "pending",
        created_at: str = "",
        language: str = "",
        has_text_layer: bool | None = None,
        family_of: str = "",
        family_keys: str = "",
    ) -> None:
        self._doc_id = doc_id
        self._root = Path(library_root).expanduser().resolve()
        self._title = title
        self._file_name = file_name
        self._page_count = page_count
        self._status = status
        self._created_at = created_at
        self._language = language
        self._has_text_layer = has_text_layer
        self._family_of = family_of
        self._family_keys = family_keys

    # ── Identity ────────────────────────────────────────────────

    @property
    def doc_id(self) -> str:
        """Return this document's identifier."""
        return self._doc_id

    @property
    def library_root(self) -> Path:
        """Return the resolved library root this document belongs to."""
        return self._root

    # ── Record properties ───────────────────────────────────────

    @property
    def title(self) -> str:
        """Return the document title."""
        return self._title

    @property
    def file_name(self) -> str:
        """Return the sanitized original filename."""
        return self._file_name

    @property
    def page_count(self) -> int:
        """Return the page count (read from the PDF at import time)."""
        return self._page_count

    @property
    def status(self) -> str:
        """Return the document status (pending | extracted | ready | error)."""
        return self._status

    @property
    def created_at(self) -> str:
        """Return the creation timestamp."""
        return self._created_at

    @property
    def language(self) -> str:
        """Return the front-page language code, or ``""`` when unknown."""
        return self._language

    @property
    def has_text_layer(self) -> bool | None:
        """Return whether the PDF carries a native text layer (None = unprobed)."""
        return self._has_text_layer

    @property
    def family_of(self) -> str:
        """Return the related publication this document belongs to, if known."""
        return self._family_of

    @property
    def family_keys(self) -> str:
        """Return the printed application/priority digits this document holds.

        The comparison behind :attr:`family_of`: digits, so the family link
        survives a language the text reader cannot read.
        """
        return self._family_keys

    # ── Serialization ───────────────────────────────────────────

    def to_dict(self) -> dict:
        """Return the record as a plain dict (suitable for JSON serialization)."""
        return {
            "doc_id": self._doc_id,
            "title": self._title,
            "file_name": self._file_name,
            "page_count": self._page_count,
            "status": self._status,
            "created_at": self._created_at,
            "language": self._language,
            "has_text_layer": self._has_text_layer,
            "family_of": self._family_of,
            "family_keys": self._family_keys,
        }

    @classmethod
    def from_dict(cls, data: dict, library_root: str | Path) -> Document:
        """Construct a Document from a dict (e.g. loaded from JSON)."""
        return cls(
            doc_id=data["doc_id"],
            library_root=library_root,
            title=data.get("title", ""),
            file_name=data.get("file_name", ""),
            page_count=data.get("page_count", 0),
            status=data.get("status", "pending"),
            created_at=data.get("created_at", ""),
            language=data.get("language", ""),
            has_text_layer=(
                None
                if data.get("has_text_layer") is None
                else bool(data.get("has_text_layer"))
            ),
            family_of=data.get("family_of", ""),
            family_keys=data.get("family_keys", ""),
        )


class DuplicateDocumentNameError(ConflictError):
    """A PDF with the same ``file_name`` already exists in the library.

    Lives in the domain so the persistence layer can raise it without importing
    the use-case module that owns the rest of the library store.
    """

    error_code = "duplicate_filename"
