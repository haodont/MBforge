"""Guard the browser write surface: library writes go through capabilities.

A browser may reach a library write only as ``POST /api/v1/capabilities/{name}``
(token-gated in ``api/http/capabilities.py::_context``), plus the §4 session actions
under ``/api/v1/agent/``, the human-owned model profiles under
``/api/v1/settings/llm``, and two human-owned library transports: the workspace
document delete button posts ``/api/v1/library/documents/delete`` after the person
confirms, and the workspace Import button posts
``/api/v1/library/documents/import`` because file bytes cannot travel through the
JSON capability body. ``test_routers_smoke.py`` proves no
``PUT``/``PATCH``/``DELETE`` is mounted but says nothing about a new **POST**, the
shape both W1 and an accident take. ``create_app(serve_frontend=False)`` runs no
lifespan, database or worker; FastAPI 0.141 keeps an included router as an opaque
``_IncludedRouter`` node, so the live surface comes from its OpenAPI document.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI

from mbforge.server.app import create_app

#: Paths that may carry a mutation. A new entry is a decision, not an accident.
WRITE_PREFIXES: tuple[str, ...] = (
    "/api/v1/capabilities/",
    "/api/v1/agent/",
    "/api/v1/settings/llm",
)
#: Destructive library actions a person performs in the browser, each behind a
#: confirmation dialog. Kept as an exact inventory so the set cannot grow quietly.
DESTRUCTIVE_LIBRARY_PATHS: frozenset[str] = frozenset(
    {
        "/api/v1/library/documents/delete",
    }
)
#: The browser's PDF import transport: the workspace Import button posts file
#: bytes the JSON capability body cannot carry. Additive (no confirmation), but
#: still an exact inventory, and the agent capability stays the path-based door.
HUMAN_LIBRARY_IMPORT_PATHS: frozenset[str] = frozenset(
    {
        "/api/v1/library/documents/import",
    }
)
#: §4 names, exactly as the plan spells them: actions, then the two read endpoints.
AGENT_PATH_NAMES = frozenset(
    {"prompt", "steer", "follow_up", "interrupt_response", "abort", "events", "state"}
)
#: POSTs that carry a query body instead of a write (list / stats / resolve / render,
#: plus the in-memory diagnostics ring buffer). A new POST outside the prefixes above
#: is justified in this frozen inventory first, or not at all.
BODY_QUERY_POST_PATHS = frozenset(
    {
        "/api/v1/chem/properties",
        "/api/v1/chem/smiles-to-image",
        "/api/v1/chem/validate-smiles",
        "/api/v1/diagnostics/errors",
        "/api/v1/library/documents",
        "/api/v1/molecule/get",
        "/api/v1/molecule/list",
        "/api/v1/pdf/document-overlay",
        "/api/v1/pipeline/queue",
        "/api/v1/pipeline/queue/logs",
    }
)
_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _surface(app: FastAPI) -> dict[str, frozenset[str]]:
    return {
        path: frozenset(method.upper() for method in item)
        for path, item in app.openapi()["paths"].items()
    }


@pytest.fixture(scope="module")
def app() -> FastAPI:
    return create_app(serve_frontend=False)


def test_only_allow_listed_paths_may_carry_a_write(app: FastAPI) -> None:
    violations: list[str] = []
    for path, methods in sorted(_surface(app).items()):
        writes = methods & _WRITE_METHODS
        if not writes:
            continue
        allowed = (
            path in DESTRUCTIVE_LIBRARY_PATHS
            or path in HUMAN_LIBRARY_IMPORT_PATHS
            or path in BODY_QUERY_POST_PATHS
            or path.startswith(WRITE_PREFIXES)
        )
        if not allowed:
            violations.append(f"{path}: {sorted(writes)} outside the write allow-list")
        elif writes != {"POST"}:
            violations.append(f"{path}: {sorted(writes)} is not a single POST action")
        elif path.startswith("/api/v1/agent/"):
            name = path.removeprefix("/api/v1/agent/").split("/")[0]
            if name not in AGENT_PATH_NAMES:
                violations.append(f"{path}: {name} is not a §4 session action")
    assert violations == []


def test_agent_prefix_carries_only_the_session_actions_and_two_reads(
    app: FastAPI,
) -> None:
    """W1 is mounted, so the §4 name gate is no longer vacuous: the prefix carries
    exactly the two reads and the five actions, and nothing else may grow there.
    A rogue ``POST /api/v1/agent/set_model`` fails both the inventory below and the
    name check in the test above, and capability invoke stays the one write door
    a browser can reach for anything that is not a session action."""
    surface = _surface(app)
    agent_paths = sorted(p for p in surface if p.startswith("/api/v1/agent/"))
    write_doors = sorted(
        p
        for p, methods in surface.items()
        if methods & _WRITE_METHODS and p not in BODY_QUERY_POST_PATHS
    )
    assert agent_paths == [
        "/api/v1/agent/abort",
        "/api/v1/agent/events",
        "/api/v1/agent/follow_up",
        "/api/v1/agent/interrupt_response",
        "/api/v1/agent/prompt",
        "/api/v1/agent/state",
        "/api/v1/agent/steer",
    ]
    assert surface["/api/v1/agent/state"] == {"GET"}
    assert surface["/api/v1/agent/events"] == {"GET"}
    assert write_doors == sorted(
        [
            "/api/v1/agent/abort",
            "/api/v1/agent/follow_up",
            "/api/v1/agent/interrupt_response",
            "/api/v1/agent/prompt",
            "/api/v1/agent/steer",
            "/api/v1/capabilities/{name}",
            "/api/v1/settings/llm/catalog/refresh",
            "/api/v1/settings/llm/profiles",
            "/api/v1/settings/llm/profiles/{profile_id}",
            "/api/v1/settings/llm/profiles/{profile_id}/activate",
            "/api/v1/settings/llm/profiles/{profile_id}/delete",
            "/api/v1/settings/llm/test",
            # The one destructive library route: the workspace delete button.
            # It is POST (no verb route exists), cancels a live job first, and
            # is confirmed in the browser before it is sent.
            "/api/v1/library/documents/delete",
            # The browser's PDF import transport behind the workspace Import
            # button; file bytes cannot travel through the capability body.
            "/api/v1/library/documents/import",
        ]
    )
