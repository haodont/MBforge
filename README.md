# MBForge

MBForge is a local AI workbench for turning molecular-science PDFs into a
searchable knowledge base. It extracts molecules and activities, keeps source
artifacts for review, and exposes search workflows through a React UI and
FastAPI backend.

## Current scope

- The agent surface is the workbench's **Research** page (`/agent`), served by
  the Python backend. The backend runs the turn loop in-process, exposes it at
  `/api/v1/agent/*`, and reaches library data through `/api/v1/capabilities`;
  read-only calls need no credential and mutating calls require
  `X-MBForge-Token`. There is no Node agent server and no terminal agent.
- PDF pipeline: Extract → Markdown → Patent. Extract is the single producer: one render drives the local layout/text/table producer and a second drives the molecule pass (MolDet + MolParser), and it mints and persists the canonical SQL `SourceEvidence` rows itself. Markdown assembles the readable document from that evidence; Patent reads it, publishes one facts artifact, and performs deterministic document-local associations. SQL is the only evidence store — there is no branch artifact. Link and Persist have been removed from the active path.
- Molecule detection and recognition with MolDetv2-YOLO26 and MolParser-Mobile-V2
  (E-SMILES) plus RDKit; page layout, text and table-structure recognition run
  entirely locally (Hiro-Layout + RapidOCR + OpenCV table grids and OCR line
  rows) — no cloud OCR service is called.
- Local storage per library: SQLite business data and document artifacts; no
  third-party knowledge-index runtime is required.
- Document library and wiki reads, evidence search, molecule search, activity
  data, and a unified review center for low-confidence molecules, unparsable
  SMILES, missing evidence, ambiguous labels, structure corrections and AI
  proposals.
- Importing is a capability (`import_pdf`), not a workspace form: it registers
  one library-local PDF, and unless `ingest.auto_enqueue_on_import` is disabled
  it queues the whole Extract → Markdown → Patent run. A document is listed
  immediately as 待处理 and settles at 已提取, 就绪 or 失败. Pipeline execution
  (Extract, Patent, cancel, retry) also runs as a capability; the queue page is
  a read-only view.
- The workbench is a display surface plus three human-owned surfaces: the
  conversation, Settings → Models, and the per-document delete button behind a
  confirmation dialog. Imports, reingest, corrections, bindings and review
  decisions all run as capabilities from the Research page; model profiles are
  added, tested and selected in Settings. The review center's
  automatic AI-assist suggestion generation and the optional LLM-led Patent
  analysis were removed; the deterministic Patent pipeline is unchanged. The
  agent may file review proposals through `propose_review`; a human still
  confirms or rejects every proposal.

The project is a research baseline. Recognition and extracted data require
human review; model loading can take several seconds on the first request.
Mobile, multi-user collaboration, and rich export formats are currently out of
scope. Track active work in [TODO/INDEX.md](TODO/INDEX.md).

## Requirements

Python 3.12, [uv](https://github.com/astral-sh/uv), Node.js 24.14.1+ and npm.
GPU is optional, but required by local MolDet/MolParser inference. The project
is distributed as its source folder and keeps all
runtime state inside it: settings, logs, model weights and the default library
root all live under `library/` next to `src/`. Copying the folder copies the
whole installation.

Dependencies are split into a core install plus three extras: `local-models`
and `gpu` (heavy AI/GPU inference) and `onnx` (CPU fallback for crop-label OCR;
mutually exclusive with `gpu` — both provide the `onnxruntime` module). `uv
sync` installs the full stack through the `dev` group. For a constrained,
core-only install use `uv sync --no-dev`; add inference support with
`pip install "mbforge[gpu,local-models]"`. Startup logs a capability summary of
which optional modules and CUDA are available.

`uv` resolves packages from the Tsinghua TUNA mirror by default (declared as the
default index in `pyproject.toml`, with `pytorch-cu128` kept as an explicit
index for `torch`/`torchvision`). A plain `pip install` is unaffected and still
uses the environment's own index configuration.

## Model weights

All inference weights are downloaded at runtime by `ResourceManager`
(ModelScope first, HuggingFace fallback) into `library/models/`. That cache
directory is the only read source, so a model reports ready only when the app
can load it straight from there — weights left under `assets/`, a repo-root
`models/` or the global HF/ModelScope caches are ignored.

A detector fine-tuned on patent pages can be supplied locally: place its file
in the catalog's cache directory (`library/models/MolDetv2/`) under the catalog
file name (`moldet_v2_yolo26n_960_doc.pt`). Upstream MolDetv2 weights are
`cc-by-nc-sa-4.0` (academic/non-commercial use; attribution and share-alike on
redistribution); check the license of any fine-tuned derivative you add.

## Quick start

```bash
uv sync
npm --prefix frontend install

# Development mode (single-process backend + Vite HMR)
npm --prefix frontend run dev:all
```

Open <http://127.0.0.1:5173> and use the **Research** page. `dev:all` starts the
backend as a single process, starts Vite with HMR, waits in one terminal, and
stops the paired process if either service exits with an error. Its default
ports are `18792` (backend) and `5173` (frontend); both fail clearly if already
in use. The agent starts with the backend and is disabled only with
`MBFORGE_AGENT=off`. A backend source edit needs a deliberate restart,
not a reload supervisor.

`npm --prefix frontend run dev` starts Vite only. Run `dev:all` for backend plus
Vite, or start the backend separately; Vite does not own or stop it. HTTP calls
use the same-origin `/api` proxy when Vite is running.

To use isolated ports (for example, a second worktree), set all values before
starting. The launcher passes the backend address to the Vite proxy, direct
frontend URLs, and backend CORS configuration:

```powershell
$env:MBFORGE_DEV_PORT = '28792'
$env:MBFORGE_DEV_FRONTEND_PORT = '25173'
npm --prefix frontend run dev:all
```

`MBFORGE_DEV_HOST` defaults to `127.0.0.1`. To run the services separately,
use `uv run python -m mbforge --host 127.0.0.1 --port 18792` and `cd frontend
&& npm run dev`. To build the frontend, run `cd frontend && npm run build`.

The API serves that build only when asked to: `MBFORGE_SERVE_FRONTEND=1` mounts
`frontend/dist/` at `/`, so the workbench and the API share one port. With the
variable unset — the default — the API stays API-only and the workbench runs on
Vite.

### PDF to SAR CSV

Convert one PDF without starting the web app:

```bash
uv run python -m mbforge -i paper.pdf -o paper-sar.csv
```

The PDF is registered in the configured library (or `--library-root`) and runs
the normal Extract → Markdown → Patent queue. If a backend is already running,
its worker claims the job; otherwise this process starts the worker. The
command writes a long-format CSV with one row per attributed structure/reading
pair. Optional filters are `--metric IC50`, `--target ...`,
`--include-unmeasured`, `--timeout 1800`, and `--force`. It exits nonzero on a
failed or timed-out pipeline; a completed document with no attributed pairs
produces a header-only CSV and reports 0 rows.

### Pipeline evidence contract

Extract mints the canonical `SourceEvidence` rows from page text, typed layout
regions, recognized table content and the molecule pass' SMILES/E-SMILES, and
persists them directly into SQLite (`{library_root}/library.db`) — SQL
is the only runtime evidence store and there is no intermediate branch artifact.
Text spans and downstream artifacts carry the resulting `evidence_id` rather
than duplicating the evidence payload.

## Capability API

MBForge exposes agent-callable capabilities under `/api/v1/capabilities`.
`GET /api/v1/capabilities` returns the manifest; `GET /api/v1/capabilities/guide`
returns a Markdown guide with input schemas. Read-only calls need no credential.
Mutating calls require `X-MBForge-Token`; the token is created at
`{library_root}/.mbforge/capability-token` and is read by the Python agent.
`submit_extraction` queues the full
Extract → Markdown → Patent run; poll `runs` (action `get`) for status, then read
`get_patent_result`. `submit_patent_analysis` re-derives Patent facts alone
when the evidence changed. `get_document_tree` reads the compressed document
catalog first: `node_id=document` lists one node per example/preparation/assay,
`node_id` expands one node at a time, and table/figure/formula groups keep their
printed caption. It is cached as `storage/{doc_id}/document_tree.json` and
rebuilt whenever the committed Patent revision changes; a leaf's `evidence_id`
is the citation handle. `search_evidence` searches extracted text across documents,
`inspect_visual` action `page_text` reads layout-guided text from one page or PDF
region.
`query_activities` is the canonical reading-level activity dataset for one
document: it returns every stored reading, including unattributed ones, with
assay, value, page, evidence ids and attributed molecule identities. It applies
no activity threshold; follow `next_offset` before claiming completeness.
PDF ingestion has one entry: the workspace Import button
(`POST /api/v1/library/documents/import`) or, for the agent, the path-based
`import_pdf` capability. The SAR surface is read-only: `GET
/api/v1/sar/{doc_id}/csv` returns one row per attributed structure/reading pair
as a long-format CSV for a ready document, and `GET
/api/v1/sar/{doc_id}/status` reports progress. See
[docs/api/README.md](docs/api/README.md).
`inspect_visual` consolidates the visual actions: `page_image` renders a stored
page or PDF-point region, `page_molecules` runs MolDet + MolParser on a stored
page/region (no base64), `molecule_image` renders a SMILES (concrete or
Markush), and `recognize_structure` recognizes caller-supplied base64 image
bytes with MolParser. Image actions return the image bytes as `image_base64`
plus `mime_type` in the capability payload; the tool row shows the payload as
JSON.
`propose_review` files an AI review proposal for a human decision; it never
applies the proposed value and refuses a target a human already decided.
`list_review_queue` returns the unified review queue (pending by default) with
each item's `kind` + `item_id`, document, page and bbox — the same identity the
review center addresses as `/review?kind=&id=`, so an agent can link the exact
decision instead of describing it.

### Research chat (web)

Open the **Research** page in the workbench. The backend runs the turn loop in
process and streams the reply over `/api/v1/agent/events`; reopening the page
replays the persisted event log and resumes the latest non-empty session.

The composer accepts screenshots and drawings with the image button or a paste:
up to four PNG/JPEG/WebP/GIF files of 6 MB each. They travel inline with the
prompt, appear in the user message, and are persisted with the session; the
active profile must use a vision-capable model. The Turn panel shows the last
request's input tokens against the active model window (falling back to the
engine's next-request estimate) and output TPS; TPS is output tokens over model
generation time, excluding tool execution. The agent reads the active model
from **Settings → Models** (stored in `settings.llm_profiles`, with `settings.llm`
kept as the active profile's legacy mirror). PydanticAI owns the Chat Completions
transport, tool loop, retries and message history. There is no provider table, no Node runtime and no second
process. Adding or activating a profile rebuilds the live agent; a change made
during a turn applies after that turn settles. The add/edit form can fill the
provider, base URL, model, context window and output limit from
[models.dev](https://models.dev/api.json); the catalog is cached under
`library/cache/models-dev.json` and a failed refresh leaves manual entry usable.

Every session exposes the capability tools, the local repository tools
(`read`, `bash`, `edit`, `write`, `grep`, `find`, `ls`), `ask`, and the migrated
state tools (`memory`, `work_state`, `goal`, `skill`, `sessions`, `research`).
Mutating capabilities need the token at
`{library_root}/.mbforge/capability-token`, so the token remains the only write
gate. Sessions are JSON files under `{library_root}/agent/sessions/`; memory,
work state, goals and research sessions live under `{library_root}/agent/`; the
event log is `{library_root}/agent/events.jsonl`.

## Verification

```bash
uv run pytest tests/ -q
uv run ruff check src tests scripts
uv run ruff format src tests scripts --check

cd frontend
npm run lint
npx tsc --noEmit
npm run test
npm run build
```

## Storage contract

`library_root` is the Python field and `libraryRoot` is the TypeScript/wire
field. It defaults to the source folder's `library/` directory, which is where
settings, logs and model weights also live, so the whole installation travels
with the folder. Document records live in the `documents` table of
`library.db`, keyed by the first 8 hex characters of the file's SHA-256 —
identical content is one document, and `file_name` is unique. The canonical layout is:

```text
{library_root}/
├── library.db                          # unified SQLite database
├── queue.lock                          # ingest-worker ownership lock
├── backups/                            # pre-mutation document snapshots
└── storage/{doc_id}/                   # document artifacts
    ├── {file_name}                     # the imported PDF, under its original name
    ├── document.md
    ├── report.json
    ├── patent_facts.json
    └── crops/{filename}                # molecule crop images
```

`source.pdf` is read only as a legacy fallback (tracked in
[TODO/INDEX.md](TODO/INDEX.md)). Use `LibraryLayout` for library and document
paths. Do not construct these paths inline.

## Documentation

Start with the [documentation index](docs/README.md).

| Need | Document |
|---|---|
| Install and product overview | [README.md](README.md) |
| AI coding rules | [AGENTS.md](AGENTS.md) |
| Architecture and code standards | [docs/wiki/architecture.md](docs/wiki/architecture.md) |
| Pipeline reference | [docs/wiki/pipeline.md](docs/wiki/pipeline.md) |
| HTTP API | [docs/api/README.md](docs/api/README.md) |
| Work priorities | [TODO/INDEX.md](TODO/INDEX.md) |
| Releases and branches | [docs/wiki/workflow.md](docs/wiki/workflow.md) |

Historical analysis, reviews, and implementation plans are kept for context;
they are not current API documentation. When documentation conflicts with the
code, verify the code and update the relevant living document.

## License

[CC BY-NC-SA 4.0](LICENSE). Non-commercial use only.

---

## 中文简介

MBForge 是面向分子科学与药物发现的本地 AI 工作台：将 PDF 文献提取为分子、活性数据和可检索知识库，并提供证据复核、分子检索与知识库笔记。当前为研究基线，自动识别结果需要人工核验。

安装与启动命令见上文；开发约束、架构、任务和历史文档见[文档索引](docs/README.md)。
