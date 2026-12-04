"""Smoke tests for all registered FastAPI routers.

Goal: ensure every router can be imported and responds to at least one endpoint
without raising an unhandled 500, and that the workbench surface stays read-only
— operations belong to /api/v1/capabilities. We do not assert deep business logic.
"""

from __future__ import annotations

from concurrent.futures import CancelledError
from contextlib import suppress

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client() -> TestClient:
    """Create a TestClient for the FastAPI app.

    Models are loaded lazily; no startup pre-warming to patch.
    """
    from mbforge.server.ingest import worker

    _orig_ensure = worker.ensure_queue_worker
    worker.ensure_queue_worker = lambda _root: True  # type: ignore[assignment]

    c = None
    try:
        from mbforge.server.app import create_app

        app = create_app()
        c = TestClient(app)
        yield c
    finally:
        if c is not None:
            with suppress(CancelledError, RuntimeError):
                c.close()
        worker.ensure_queue_worker = _orig_ensure


# One representative endpoint per router registered in app.py.
# Format: (method, path, request_body_or_query, expected_status_in)
ROUTES: list[tuple[str, str, dict | None, tuple[int, ...]]] = [
    # health (mounted at /api/v1)
    ("GET", "/api/v1/health", None, (200,)),
    # library
    ("GET", "/api/v1/library/status", None, (200,)),
    ("POST", "/api/v1/library/documents", {}, (200,)),
    # pipeline
    ("GET", "/api/v1/pipeline/worker/status", None, (200,)),
    # molecule
    ("POST", "/api/v1/molecule/list", {}, (200, 422)),
    # chem
    ("POST", "/api/v1/chem/validate-smiles", {}, (200, 422)),
    # pdf document overlay
    ("POST", "/api/v1/pdf/document-overlay", {}, (200, 422)),
    # review
    ("GET", "/api/v1/review/stats", None, (200,)),
    (
        "POST",
        "/api/v1/review/decide",
        {"kind": "missing_evidence", "item_id": "missing", "action": "reject"},
        (200,),
    ),
    # diagnostics
    ("GET", "/api/v1/diagnostics/stats", None, (200,)),
    # repository documentation pages
    ("GET", "/api/v1/docs/pages", None, (200, 400)),
    # capabilities — the only write door
    ("GET", "/api/v1/capabilities", None, (200,)),
]

#: Operation routes the workbench used to own. Each is now a capability.
REMOVED_OPERATION_PATHS = [
    "/api/v1/library/import",
    "/api/v1/library/configure",
    "/api/v1/documents/reingest",
    "/api/v1/pipeline/enqueue",
    "/api/v1/pipeline/queue/batch/cancel",
    "/api/v1/molecule/create",
    "/api/v1/molecule/bulk-delete",
    "/api/v1/review/clear",
    "/api/v1/detection-cache/save",
    "/api/v1/resource/download",
    "/api/v1/moldet/extract-pdf-page",
    "/api/v1/pdf/render-pages",
]


def test_every_router_endpoint_responds_without_500(client: TestClient) -> None:
    """Every registered router serves its representative endpoint without 500."""
    for method, path, payload, expected_status in ROUTES:
        if method == "GET":
            response = client.get(path)
        elif method == "POST":
            response = client.post(path, json=payload or {})
        else:
            pytest.fail(f"Unsupported method: {method}")

        assert response.status_code in expected_status, (
            f"{method} {path} returned {response.status_code}: {response.text}"
        )


def test_the_http_surface_carries_no_library_operations(client: TestClient) -> None:
    """No PUT/PATCH/DELETE route is mounted, and the removed operation paths stay
    absent. The browser-reachable writes are all POST: ``documents/delete``
    (behind a confirmation dialog), ``documents/import`` (the workspace Import
    button), ``review/decide`` (the review center's confirm/reject), model
    settings, and the SAR upload."""
    schema = client.app.openapi()
    paths = schema["paths"]

    mutating = {
        f"{method.upper()} {path}"
        for path, item in paths.items()
        for method in item
        if method in {"put", "patch", "delete"}
    }
    assert not mutating, f"mutating routes still registered: {mutating}"

    still_mounted = [path for path in REMOVED_OPERATION_PATHS if path in paths]
    assert not still_mounted, f"operation routes still registered: {still_mounted}"

    # The capability invoke route is the one library write door, and it is
    # token-gated. Model profiles are a human-owned settings surface.
    assert "/api/v1/capabilities/{name}" in paths
    assert "/api/v1/settings/llm" in paths
    assert "/api/v1/settings/llm/profiles" in paths
    assert "/api/v1/settings/llm/catalog" in paths
