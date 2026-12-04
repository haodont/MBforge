# Repository Guidelines
MBForge is a local AI workbench that turns molecular-science PDFs into a searchable knowledge base. The current pipeline is `Extract → Markdown → Patent`; Extract runs the layout/text/table producer and the molecule (MolDet + MolParser) pass and mints and persists the canonical SQL `SourceEvidence` rows itself, Markdown assembles the readable document from that evidence, and Patent reads it, publishes the unified facts artifact, and performs deterministic document-local associations. SQL is the only evidence store — there is no branch artifact. Link and Persist are removed from the active path. Read `TODO/INDEX.md` before changing pipeline, storage, or APIs.

## rule to design a test
- mark associated functions at the top of the test file
- function and type restrictions are more important than a lot of tests
- always try to use a larger usage test instead of several mini single tests
- try to reuse tests that already exist

### Patent/activity parsing rules: the three-part admission gate
A change to a deterministic Patent or activity rule (a regex, a vocabulary, a
threshold, or a new inference) is a corpus-specific adaptation unless all three
parts are present. A rule that only makes one patent parse is a bug in the
parser, not a feature:
1. **Real printed string** — the test uses a string actually printed in a named
   source document (patent number + page where known), not an invented example.
2. **Rejected neighbour** — the same test asserts a look-alike that must *not*
   fire, so the rule has a semantic boundary rather than matching everything.
3. **Cross-document check** — the rule is exercised against at least one other
   corpus shape, and existing keys/behaviours on the first document are asserted
   unchanged (no key moves, no earlier reading is dropped).

Vocabularies and thresholds that come from one corpus belong in
`AppConfig.patent_rules` (`foundation/config.py`), not as literals in a parser.
The built-in grammar stays the default; configured patterns and labels only
*extend* it, so an untouched settings file parses byte-for-byte as before. A
new spelling is a settings edit plus a three-part test, never a source edit keyed
to a document id.

## Project Structure & Architecture

- `src/mbforge/`: FastAPI backend, organized as five layers plus one support package. `domain/` owns pure business types and rules; `service/` owns DTOs, use cases, pipeline orchestration, ports, and the agent-callable capability registry (`service/capabilities/`); `db/` owns SQLite/filesystem persistence; `api/http/` validates HTTP requests and delegates; `server/` owns runtime services (process governance, ingest queue/worker, model/resource management) and `server/app.py` is the composition root; `foundation/` is the shared support package (config, paths, errors, logging, small runtime contracts) with the model inference backends under `foundation/inference/`.
- Durable processing state is **one `jobs` row per document generation** (`pending`/`processing`/`finalizing`/terminal), enforced by a partial unique index; `job_logs` holds stage events and `documents.current_job_id` is the projection pointer. A job runs the `extract → markdown → patent` suffix in one worker thread, so there is no per-stage queue row, dependency table, or `attempt` column. Retry creates a new job from the failed stage; re-enqueue cancels the live job first. `InferenceService` is the process-wide MolDet/MolParser batch scheduler; pipeline code reaches models through `get_runtime()` proxies, never by importing a backend directly.
- `src/mbforge/service/agent/` + `src/mbforge/server/agent_host/`: the Python agent. PydanticAI (`service/agent/runtime.py`, `foundation/llm/model.py`) owns the provider transport, tool loop, streaming events, retries, steering/cancel and message history. `service/agent/` adds the workbench contract translation (`engine.py`), context trimming (`context.py`), session persistence (`session.py`), the migrated stores (`memory.py`, `work_state.py`, `goals.py`, `skills.py`) and the tool surface (`tools/`: capability tools, local repository tools, `ask`, state tools, `research`). `server/agent_host/python_agent.py` is the backend's in-process session: it mints the `contracts.agent` event envelope, persists `{library_root}/agent/events.jsonl`, and serves `/api/v1/agent/*`. The browser is the only agent surface; there is no separate agent process, no Node runtime and no terminal agent.
- `frontend/src/`: React and TypeScript UI — a **display surface plus five human-owned write surfaces**: the web conversation, the model settings page, the one destructive per-document delete, the workspace PDF import button, and the review center's confirm/reject. It renders documents, the PDF page with evidence bboxes and an example-split contents tab (each row shows its spatially attributed structure count), the molecule library, the review queue and the processing queue; all other library writes go through a capability reached from the web conversation, and the Import button is only the browser's PDF byte transport. Keep REST clients in `api/http/` (reads plus the settings, delete, PDF-import and review-decision writes), React Query hooks in `api/query/` (no `useMutation`), and components in `components/`. The mounted HTTP surface is reads, `/api/v1/capabilities`, the §4 session actions, `/api/v1/settings/llm`, the read-only SAR export endpoints `/api/v1/sar/{doc_id}/status` and `/api/v1/sar/{doc_id}/csv`, the one destructive route `/api/v1/library/documents/delete` (the workspace delete button behind a confirmation dialog), the human PDF import route `/api/v1/library/documents/import` (the workspace Import button; multipart bytes cannot travel through the JSON capability body), and `/api/v1/review/decide` (the review center's confirm/reject, submitted by the person's click); no `PUT`/`PATCH`/`DELETE` verb route exists, and detection-cache editing and molecule CRUD remain removed. The human review gate is one use case with two human surfaces: the review center posts the click directly, and `decide_review` is called only after the person answers in the conversation. The Settings page owns model profiles only: add/edit/delete/test/activate, keys are never returned, and a saved profile rebuilds the live agent (or applies after the current turn). Its provider/model pickers read the cached models.dev `api.json` (`GET /api/v1/settings/llm/catalog`, one provider's models per request); a failed refresh keeps the last cache and never blocks manual entry.
- Frontend UI must reuse the existing component library (`components/ui`) for panels, tabs, buttons, badges, loading, and collapse behavior. Before creating a new interaction or visual primitive, check the library and prefer composition; do not reimplement an existing component's behavior locally.
- Patent facts reads must use the shared committed-snapshot use case, including the HTTP document endpoint. Projection status is observed on read and excluded from stored payloads; evidence-tool coverage records actual returns and truncation, not semantic verification. The Patent stage is deterministic: the optional LLM-led Patent analysis, its gap tools and the research/review-assistant surfaces that carried them are removed.
- Agent-callable capabilities live in `service/capabilities/` and are exposed at `/api/v1/capabilities` (manifest, guide, invoke). Read-only calls need no credential; mutating calls require `X-MBForge-Token` from `{library_root}/.mbforge/capability-token`. The HTTP adapter only resolves the active library and serializes; mode checks and handlers stay in the registry. `service/agent/tools/capabilities.py` compiles the manifest into tool definitions and `server/agent_host/python_agent.py` executes them over the token-gated HTTP route. `import_pdf` registers a library-local path and, unless `ingest.auto_enqueue_on_import` is disabled, queues the whole Extract → Markdown → Patent run itself.
- The read-only `get_api_surface` capability reports the live HTTP routes and their request-model fields (types, required flags, defaults, aliases, constraints); call it instead of guessing a route or payload.
- `tests/unit/`: backend tests; frontend tests are colocated as `*.test.ts` or `*.test.tsx`. Long-term documentation belongs in `docs/`.

Dependencies flow downward `api → service → db`; `service`/`db`/`api` may use the `foundation` support package but never a layer above them. `domain/` must not import service, db, api, or server; `service/` must use ports instead of concrete db/runtime adapters; `api/` must use service use cases and ports; `server/app.py` wires the concrete repository/runtime providers. Request bodies must be typed Pydantic models, not raw `dict`s. Use `LibraryLayout` for library and document paths. The database is `{library_root}/library.db`; artifacts are under `{library_root}/storage/{doc_id}/`. `library_root` defaults to `<source_root>/library`, which is also the app data directory for settings, logs and model weights. Document records live in the `documents` table (doc_id = the first 8 hex characters of the file bytes' SHA-256, `file_name` unique); the stored PDF sits at `storage/{doc_id}/{file_name}`. The 8-character doc_id is both the stored key and the human/agent handle; the exact file name or title also resolves. A library created before the shortening keeps full-digest ids, which still resolve by exact match.

## Agent Runtime

- One conversation is one PydanticAI `Agent` inside the backend; `AgentEngine` (`service/agent/engine.py`) translates its stream into the workbench updates and persists the session. PydanticAI owns the tool loop, retries, streaming, steering/cancel and message history; the request limit is the step budget.
- The tool surface is the capability manifest plus local repository tools (`read`, `bash`, `edit`, `write`, `grep`, `find`, `ls`), `ask`, the state tools (`memory`, `work_state`, `goal`, `skill`), `research` and `subagent`. Capability calls go back through `/api/v1/capabilities/{name}` so the capability token remains the only write gate. `research` runs 1-5 read-only workers on the same runtime with a filtered manifest; `subagent` runs one self-contained read-only task in a temporary context (presets in `{library_root}/agent/subagents.json`, progress as UI-only `subagent` events). The main agent owns synthesis, verification, writes, goal, review decisions and memory.
- The agent owns one durable conversation at `{library_root}/agent/conversation.json` (PydanticAI message history, saved compacted). There is no session list, switch or `sessions` tool; the host migrates the newest non-empty legacy `agent/sessions/` file once and archives the rest. Memory, work state and goals live under the same `agent/` directory; `{library_root}/agent/events.jsonl` is the replayable contract event log and `GET /api/v1/agent/events` is `Last-Event-ID`-aware.
- The model is the active profile in `AppConfig.llm_profiles` (legacy `settings.llm` mirrors it). The Settings page writes through `/api/v1/settings/llm`; a save while a turn is in flight is marked pending and the host rebuilds the engine with the new profile at the next idle moment. The capability token still gates every library write; model settings are a human UI write, not an agent capability.
- The agent emits `contracts.agent` events only; the frontend owns rendering. A tool result travels as the capability's own structured `payload` (bounded to 256 KiB per event), and the model sees a text projection with `ref` handles for citable evidence rows.

## Model & OCR Backends

- Molecule recognition is two-model: MolDetv2-FT (YOLO26, `foundation/inference/moldet_v2_ft.py`) detects structure bboxes on fitz-rendered PDF pages; MolParser-Mobile-V2 (`foundation/inference/molparser.py`, E-SMILES 2.0: `<d>` dummy attachments, `<r>` ring-level regio-uncertain groups) turns each crop into Layer-1 SMILES + Layer-2 E-SMILES (`SMILES<sep>EXTENSION`, trailing bare `<sep>` must be stripped). RapidOCR (`foundation/inference/ocr/crop_labels.py`) only reads compound-number labels off crop offcuts — enrichment only, silently empty on failure; never let it fail extraction.
- Page layout and page text are **local-only**: the Extract branch runs Hiro-Layout (`foundation/inference/hiro_layout.py`) on a 144 DPI render, merges/orders its regions, and reads text with the local RapidOCR reader (`foundation/inference/ocr/page_text.py`). There is no cloud OCR provider, no OCR fallback chain, and no `AppConfig.ocr` — never reintroduce one. Configure the branch via `AppConfig.layout`.
- Table structure recognition has one backend, `foundation/inference/table_opencv.py`. A drawn horizontal/vertical rule grid is read directly; a borderless table rebuilds printed rows from OCR line geometry, folds wrapped row continuations, and splits side-by-side panels. Cell text goes through the configured page-text OCR facade (`table_ocr.py`), molecule drawings are masked before OCR, and `[MOL:n]` tokens are written into the owning cell. There is no SLANet model in the pipeline or in `REQUIRED_PIPELINE_MODEL_IDS`. Cross-page table continuations are stitched only in the Markdown view; the page-local `SourceEvidence` rows stay separate and every fragment's evidence id is retained.
- Model weights resolve through `ResourceManager`, whose cache directory (`library/models`, overridable via `model_cache_dir`) is the only download target and the only read source. Downloads are ModelScope-first with a HuggingFace fallback; the SDK path verifies its snapshot and falls back to direct HTTP when it writes nothing. Each backend loads its model **once per process** into a singleton reused by every task, and a failed load is cooled down (`foundation/inference/load_guard.py`) instead of retried per crop. Tests must not require model weights or network.
- The chat LLM is owned by Python through PydanticAI: `foundation/llm/model.py` builds one `OpenAIChatModel` from the active `AppConfig.llm_profiles` entry (with `AppConfig.llm` kept as its legacy mirror), and `service/agent/runtime.py` registers capability/local/state tools with `Tool.from_schema`. Never add a second provider table, a model-list probe, or a parallel turn loop.
- `TODO/INDEX.md` records the current pipeline facts, known inconsistencies, and pending work.

## Build, Test, and Development Commands

Use Python 3.12, `uv`, Node 24.14.1+, and npm:

```bash
uv sync
npm --prefix frontend install
npm --prefix frontend run dev:all
uv run pytest tests/ -q
uv run ruff check src tests scripts
uv run ruff format src tests scripts --check
npm --prefix frontend run lint
npm --prefix frontend run test
npm --prefix frontend run build
```

The combined dev command runs the single-process backend (the Python agent is started inside it) and Vite HMR. The agent is disabled only with `MBFORGE_AGENT=off`. Stop verification servers; defaults are ports 18792 and 5173.

## Coding Style & Naming Conventions

Python uses four spaces, Ruff formatting, type hints, `snake_case`, and `PascalCase` classes. Log with `get_logger(__name__)`; use typed `MBForgeError` API errors and avoid `print()` or bare `except`. Use MolParser E-SMILES for molecule recognition. TypeScript is strict: use `PascalCase` components, `useCamelCase` hooks, `@/` imports, and `import type`.

Ruff enforces these conventions from source: library code never prints (`T20`; CLI entrypoints and `scripts/` are exempt), a broad `except Exception` catch must re-raise, log with a traceback (`.exception()`), or carry `# noqa: BLE001 - <reason>`, logging uses lazy `%s` formatting and `.exception()` inside handlers (`G`/`LOG`), async functions stay free of blocking calls (`ASYNC`), and function complexity stays at or below 15 (`C901`) unless the definition carries an explicit exemption. The frontend runs ESLint `strictTypeChecked` with `consistent-type-imports` enforced.

## Testing Guidelines

Test count and coverage percentage are not goals. Every new or expanded test MUST pass this admission gate:

1. Name the concrete regression or externally observable contract it protects.
2. Show that the behavior is not already protected by an existing test.
3. Choose the lowest single layer that can prove it without asserting implementation details.

If any answer is missing, do not add the test. Tests are allowed only for a reproduced bug; a public API, storage, pipeline, or cross-module contract; a critical user workflow; or a non-trivial branch/error boundary where failure could silently corrupt data, return a materially wrong result, or bypass security/error handling.

Tests MUST NOT cover pass-through wrappers, getters/setters, constants, type declarations, static defaults, framework/library behavior, mock call sequences without an outcome assertion, private helpers already covered through a public boundary, cosmetic markup/copy/CSS, equivalent input permutations, or the same contract at unit, integration, and UI layers. Do not add tests solely because code is new, a branch exists, or coverage decreases.

Default to one behavior, one test, at one layer. Extend the nearest existing test before creating a file; create a test file only for a new contract with no suitable home. Parameterize only genuinely distinct boundaries. A behavior-preserving refactor adds no tests. When changing an area, consolidate or remove tests that duplicate stronger coverage or break on internal refactors while behavior is unchanged; do not perform unrelated mass deletion.

Name focused tests `test_<behavior>_<scenario>`. Prefer `tmp_path` and the minimum real schema needed by the contract; add legacy-schema cases only when compatibility is itself an approved contract. Run the smallest affected test set while iterating and report the exact verification scope. Run full backend and frontend suites only for shared infrastructure, cross-module/public-contract changes, release validation, or when explicitly requested.

## Commit & Pull Request Guidelines

Use Conventional Commits, such as `refactor(pipeline): simplify stage flow`. Keep one logical change per commit and stage only related paths. PRs should include scope, linked Issue/TODO, verification, risks/rollback, and screenshots for UI changes.

## Security & Configuration

Never add secrets, PDFs, logs, runtime library data, or unapproved model weights. Read global settings through `mbforge.foundation.config`; use `library_root` in Python and `libraryRoot` in TypeScript. Local SQLite is disposable development data: update the canonical schema directly and add migrations only after an owner-approved ADR establishes compatibility requirements.
