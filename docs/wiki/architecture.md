# Backend architecture

MBForge follows a small layered backend: five layers, plus the neutral
`ports/` and `contracts/` packages and the `foundation/` support package.

| Layer | Responsibility | May depend on |
|---|---|---|
| `domain` | Molecular, evidence, review, and Markush rules | stdlib, `foundation` |
| `db` | SQLite/filesystem persistence and repository implementations | `ports`, `contracts`, `domain`, `foundation` |
| `service` | Use cases, pipeline orchestration, DTOs | `domain`, `foundation`, `ports`, `contracts` |
| `api/http` | FastAPI input validation and response mapping | `service`, `ports`, `contracts`, `foundation` |
| `server` | Runtime services (model/OCR lifecycle, processes, ingest queue/worker) and `app.py`, the composition root | `service`, `foundation` |

Two neutral packages sit below the layers so a lower layer never imports the
layer above it:

- `mbforge/ports/` owns the repository and runtime protocols
  (`repositories.py`, `runtime.py`, `pipeline.py`) and their install/lookup
  helpers. They moved out of `service` so the concrete `db` adapters implement
  them without importing `service`.
- `mbforge/contracts/` owns the cross-layer request/read models (molecule,
  Markush) that a `db` adapter or a port must reference. The owning `service`
  DTO modules re-export these names for their existing callers.

`foundation/` is the one cross-cutting support package — config, paths, errors,
logging, IDs, library layout, queue contract — plus the model inference backends
under `foundation/inference/` (MolDet, MolParser, Hiro-Layout, OpenCV table grids, RapidOCR).
It is imported by every layer but depends on none of them. `foundation/inference/assets.py`
defines the `ResourceResolver` protocol; the composition root injects the concrete
`ResourceManager` through it, so the inference backends no longer import `server`.

Use cases obtain persistence through `get_repositories(library_root)` and
runtime capabilities through `get_runtime()`. The concrete implementations
are installed once by `create_app()` and by the test composition root.

The repository set contains database, evidence, review, and artifact
stores. The runtime provider contains model lifecycle, MolDet, MolParser, OCR,
process, and ingest worker capabilities. This keeps HTTP and service modules
independent of SQLite and heavyweight model imports.

The chat LLM is outside the business layering but inside the backend:
PydanticAI is the agent runtime, and `foundation/llm/model.py` constructs the
one OpenAI-compatible model from the `llm` section of `settings.json`. The
in-process session under `server/agent_host/` serves `/api/v1/agent/*`; there is
no second process, Node runtime, provider default table, model list or probe.

Patent facts use SQL `patent_analysis_state` as the committed authority and
`patent_facts.json` as a rebuildable projection. HTTP reads use the same
committed-snapshot reader as the review tools and return observed projection
status. The Patent stage itself is deterministic; the optional LLM-led analysis
and the research/review-assistant surfaces that hosted it were removed.

Paths have one authority: `LibraryLayout` for library and document paths, plus
the artifact store for document records and cached PDF text. The database remains
a single SQLite file at the library root.

`service/capabilities/` is the single registry of agent-callable tasks. The HTTP
adapter under `api/http/capabilities.py` only resolves the active library,
validates the edit-mode token, and serializes the registry response; it never
reimplements handlers or mode checks. `service/agent/tools/capabilities.py`
compiles the same manifest into PydanticAI tools; the web Agent page is the only
agent surface.

Document-scoped capabilities take a document *reference*: the 8-character
`doc_id`, the exact file name, or the exact title. The registry resolves it to
the canonical `doc_id` before the handler runs
(`service/use_cases/documents/document_refs.py`). Matching is exact; an
ambiguous reference is rejected instead of guessed. A library created before
the id shortening stores full-digest ids; those still resolve by exact match,
while `resolve_document` reports the stored id.

The React workbench is a display surface: it shows documents, the PDF page with
its evidence bboxes, the molecule library, the review queue and the durable
processing queue, and it performs no operation. Every write — import, reingest,
run control, structure promotion, attribution and review decisions — goes
through a capability reached from the Agent conversation, so the HTTP surface
mounts reads plus `/api/v1/capabilities` and the `/api/v1/agent/*` session
actions only. No `PUT`/`PATCH`/`DELETE` route exists, and
`tests/unit/test_routers_smoke.py` asserts both halves of that boundary.

A document row carries descriptive facts beside its identity: `language`,
`has_text_layer` and `family_of`, shown as tags while the title stays the
publication number. Extract derives the first two from the front page
(`service/use_cases/documents/front_page.py`); a scan's language is its
publication jurisdiction's, not its OCR's, because the reader's Han guesses on
Korean and English scans are not evidence. `family_of` awaits the
patent-retrieval priority-key work and is only carried by backfill today.

The review center records a person's confirm/reject directly through
`POST /api/v1/review/decide`, which runs the per-kind decision handler
(`review_queue.decide_items`). The conversation path remains: `propose_review`
files a suggestion, the agent shows the item with a
`[[ui:review:<kind>:<item_id>]]` link and asks, and only the person's answer
becomes a `decide_review` call. Both paths share the same handler, so a
confirmed correction still writes the SMILES and a confirmed proposal still
applies its payload. A `scope` batch must name a kind, document or target kind;
an unnarrowed scope is refused rather than deciding the queue.
