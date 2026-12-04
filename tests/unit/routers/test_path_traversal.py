"""Path-traversal hardening for the library read router.

User-supplied ``doc_id`` and ``rel_path`` values must not escape the configured
library storage layout. The write routes that used to carry the same boundary
(import, moldet, detection-cache, render-pages) are gone; these are the reads
the workbench still serves.
"""

from pathlib import Path

from fastapi.testclient import TestClient

_TRAVERSAL_DOC_IDS = [
    "../etc/passwd",
    "..\\Windows\\System32",
    "foo/bar",
    "foo\\bar",
]

_TRAVERSAL_CROP_PATHS = [
    "../etc/passwd",
    "../../secret",
    "sub/../../../secret",
]


def test_library_crop_rejects_traversal_rel_path(
    app_client: TestClient, tmp_library: Path, sample_pdf: Path
) -> None:
    """Crop reads refuse any ``rel_path`` that escapes the document folder."""
    from mbforge.service.use_cases.documents.library import LibraryStore

    doc = LibraryStore.get(str(tmp_library)).add_document(sample_pdf)

    for rel_path in _TRAVERSAL_CROP_PATHS:
        response = app_client.get(
            f"/api/v1/library/documents/{doc.doc_id}/crop",
            params={"rel_path": rel_path, "library_root": str(tmp_library)},
        )
        assert response.status_code == 403, f"rel_path={rel_path!r}: {response.text}"
        data = response.json()
        assert data["success"] is False
        assert data["error_code"] == "path_traversal"


def test_library_document_reads_reject_traversal_doc_id(
    app_client: TestClient, tmp_library: Path
) -> None:
    """A traversal ``doc_id`` is refused, not an unhandled layout error.

    ``LibraryLayout`` raises a plain ``ValueError`` for an unsafe id; the route
    boundary must turn it into an MBForgeError envelope before it reaches the
    exception handler as a 500. An id carrying a path separator may not match
    the route at all and answers 404, which is equally safe.
    """
    for suffix in ("file", "markdown", "report", "patent-facts"):
        for doc_id in _TRAVERSAL_DOC_IDS:
            response = app_client.get(
                f"/api/v1/library/documents/{doc_id}/{suffix}",
                params={"library_root": str(tmp_library)},
            )
            case = f"{suffix} doc_id={doc_id!r}"
            assert response.status_code in (400, 403, 404), f"{case}: {response.text}"
            if response.status_code != 404:
                data = response.json()
                assert data["success"] is False, case
                assert data["error_code"] in {"invalid_path", "path_traversal"}, case
