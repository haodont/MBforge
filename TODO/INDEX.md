# MBForge TODO index

Current pipeline facts, open work, and environment rules. Entries before
2026-11-16 are in git history (`git log -p -- TODO/INDEX.md`); deep rationale
lives in the linked docs, not here.

## Current pipeline

`Extract → Markdown → Patent` is one queue run per document
(`IMPORT_STAGES` in `service/use_cases/pipeline/ingest.py`), so an import or
reingest finishes with Patent facts; `submit_patent_analysis` remains for
re-deriving facts alone after the evidence changed.

- **Extract** owns the document: the layout/text/table producer and the molecule
  pass (MolDetv2-FT + MolParser) run concurrently, then the stage mints and
  persists the canonical `SourceEvidence` rows itself. SQL is the only evidence
  store; there is no branch artifact.
- **Markdown** assembles the readable document from SQL evidence.
- Cross-page table continuations are stitched only in the Markdown view: the
  first fragment supplies the header, later fragments add data rows, and every
  fragment's `evidence_id` is retained. SQL evidence rows stay page-local.
- **Patent** is deterministic and single-pass: it reads SQL evidence once,
  publishes `storage/{doc_id}/patent_facts.json`, and re-persists only the
  molecules it can link to a reading. No LLM call exists in the backend.
- **Document catalog** is a derived read surface, not a second evidence store:
  `get_document_tree` builds `storage/{doc_id}/document_tree.json` from the
  committed Patent facts + SQL evidence, with one node per
  example/preparation/assay and table/figure/formula groups that keep their
  caption. The cache is reused only while its version/doc_id/revision match;
  leaves keep one `evidence_id` for citation.
- **Label resolution** has one entry point,
  `service/pipeline/detection/drawing_labels.py`: `repeated_print → page_text →
  caption_lexicon`, with the document spelling census computed once. The
  constrained caption decoder lives in
  `foundation/inference/ocr/designation_decode.py`.
- **Readings** are first-class SQL rows: `measurements` (no structural
  requirement) plus `measurement_attribution` (reading → structure links).
  A publication deletes and re-inserts a document's readings in one
  transaction; because a measurement id is a content hash, a reading that comes
  back keeps its human/agent link, and one that does not takes its link with
  it. Rule links are recomputed. No second table parks links.
  **Cost**: a pipeline clear (`reingest_document`) drops the links with the
  readings, so human/agent adjudications do not survive a reingest.
- **Models** resolve through `ResourceManager` into one cache directory
  (`library/models`); the queue claims no row until
  `REQUIRED_PIPELINE_MODEL_IDS` (`moldet`, `molparser`, `hiro_layout`) are
  ready. Table structure recognition is `table_opencv`: drawn rules become a
  cell grid, and borderless tables rebuild printed rows from OCR line geometry.
- **LLM ownership**: PydanticAI is the agent runtime. `foundation/llm/model.py`
  builds one `OpenAIChatModel` from `AppConfig.llm`; `service/agent/runtime.py`
  registers tools with `Tool.from_schema`; `server/agent_host/python_agent.py`
  serves `/api/v1/agent/*` in-process. No module under `src/mbforge/` imports a
  vendor chat SDK directly, and there is no provider default table or model-list
  probe.
- **Layers**: `api → service → db`, with ports in `mbforge/ports/` and neutral
  request/read models in `mbforge/contracts/`; `domain/` imports none of them.
  `foundation/` is the shared support package (`chemistry`, `ids`, `layout`,
  `inference/`).

Conventions: operation suffixes are stripped and URLs joined by
`URL`-based helpers (`agent/src/tools/endpoint/provider.ts`); cross-business
imports use absolute `mbforge...` paths; `docs/wiki/pipeline.md` is the
per-stage contract.

## Open work

- **Simplified jobs + global inference** — Phase 1–4 landed:
  [`plan-simplified-jobs-inference.md`](../docs/plan-simplified-jobs-inference.md).
  One `jobs` row per document generation, one worker thread per job, and an
  in-process inference scheduler that batches MolDet/MolParser across documents.
- **Data-flow optimization** — staged plan:
  [`data-flow-optimization.md`](data-flow-optimization.md). Source audit:
  `docs/wiki/data-flow.md` §7. L0–L1 landed; L2 blocked on a persisted
  table-cell mapping; L3 needs a binding-corpus regression run.

### Data-flow optimization — remaining (L2–L4)

Details, design notes and per-level verification: see the plan linked above.

- [ ] **L2 — one table-token identity contract (R2).** Persist the Extract-side
  `token/label -> mol_id` mapping (staging sidecar or evidence payload), then let
  Patent bind a table row by the printed label without re-deriving bbox/order.
  Keep the bbox/order fallback until the map exists. Test both a table whose
  label was read and one where only `[MOL:n]` tokens remain.
- [ ] **L3 — one label-ownership engine (R3).** Feed page-text designations into
  `assign_labels` as `LabelRead` values and remove the greedy
  `assign_text_labels` matcher; keep `page_designations`/caption spelling as the
  adapter. Gate: before/after binding counts on 94dd, 8cb5, 44b8, 5a28 plus a
  page where the two engines disagreed.
- [ ] **L4 — write boundaries (R12, R6).** R12: write `document.md` into
  `.staging/` and promote it with crops at attempt end, so a failed Patent leaves
  the old markdown + old facts. R6: Patent writes only structures it recovered
  or promoted; activity and attribution updates target Extract-written rows.
- **Accepted duplication, no action:** R7 (readings table + snapshot + file
  projection), R9 (`source_evidence` vs `molecule_detections`), R10 (run views),
  R11 (`BoundStore` adapter). Rationale is in the plan.

### Binding backlog (201/235 = 85.5%; 94dd and 8cb5 re-measured 2026-11-16)

| document | doc_id prefix (legacy) | attributed | of | remaining reasons |
| --- | --- | --- | --- | --- |
| CN119504738A | 31fc28463eaa | 18 | 18 | — |
| CN120118069A | 6f7496525086 | 68 | 69 | no_printed_designation 1 |
| CN120329282A | 44b8daedf307 | 23 | 27 | label_not_read 2, structure_detected_unmatched 2 |
| CN121270515A | 5a288b034d16 | 29 | 34 | no_printed_designation 5 |
| CN121717757A | 94dd6070bbd4 | 35 | 42 | label_not_read 6, structure_detected_unmatched 1 |
| CN120943813A | 8cb5ee26222b | 28 | 45 | group_caption 9, sdm 3, label_not_read 3, no design. 2 |

The two Patent fixes are now verified by run (`submit_patent_analysis`
20261116065030 on 94dd, 20261116065034 on 8cb5): the `1`/`I` tally in
`candidate_owns_designation` and the entryless example binding each added
readings — 94dd 32 → 35 of 42, 8cb5 24 → 27 of 45. 44b8 and 5a28 were not
re-measured after the 2026-11-16 label/OCR changes; verify with
`query_activities` / `explain_reading` before quoting them.
- **`designation_group_caption` (9, all 8cb5) is declared unsupported**: one
  caption names a stereoisomer family; picking a member is an invention.
  `docs/known-limitations.md` says what a real solution needs.
- **`structure_detected_unmatched`** splits into an empty entry side (fixed by
  the example binding above) and two different structures printed under one
  number (settle by printed mass at the patent's 0.6 Da, else a human with
  `inspect_visual(page_image)`).
- **`label_not_read`** is what the 2026-11-16 label resolver targets; re-measure
  before adding another geometry/decoder pass.
- **`no_printed_designation` (8 readings) has never been examined**: read the
  table header and row with `inspect_visual(page_text)` and decide whether the
  header supplies the space (transposed table) or the row is a control/species
  marker.

### OCR accuracy

Engine choice is closed twice over (medium/UniRec/Indra, knob sweep); see
`docs/ocr-selection.md`. Remaining work is guard-level, in priority order:
run the mass referee over `Chemical Formula / Exact Mass` regions at extraction
time; join hyphenated line breaks by layout block; re-read regions much shorter
than their native text (the bounded region retry is already implemented).

Table crops are re-rendered from the PDF at `layout.table_ocr_dpi` (default
300) while layout bboxes and `[MOL:n]` tokens stay in the contract render
space. A table whose layout crop is already 12 MP or larger reuses that render:
two 2560x3300 pt library pages would otherwise allocate ~180 MB per full-page
table for no more printed detail.

Every table cell is now read independently (ruled-cell boxes, or borderless
row/column boxes) and carries `confidence` plus `source` (`cell`/`line`/
`molecule`/`empty`) on the layout region's `table_cells`. A cell read below 0.6
falls back to the line OCR when one exists, and the page stats report
`table_cells_low_confidence`; `inspect_visual(page_text)` returns the cell list.

Extract persists those reads in `table_cell_ocr` beside the canonical evidence
row and files one `table_cell_ocr` review item for each independently-read cell
below 0.6. The item id is stable per evidence + row + column, so a re-run
upserts rather than duplicates and a human decision keeps its status. The
review payload carries the cell text, grid position and confidence; document
deletion clears the cell rows with the evidence.

Text bbox has one source (the Hiro-Layout region box); RapidOCR's line boxes are
already computed per page but only used for attribution and ordering. **This was
measured and closed on 2026-11-23** — do not reopen it without new evidence.
`docs/qa/text-bbox-sources-20261123.md` §7 has the numbers: over 19 pages / 7
documents / 1388 lines, every discarded high-confidence line (24.5%) sits inside
a typed region that another path owns — structure atom labels (`molecule`),
table text (`tab`), page furniture (`header`/`footer`) — with exactly one line
falling on blank space, the region-level OCR holds p5 = 0.991 of the native
text's characters, and 0 of 309 text regions ended up empty. So neither line-box
persistence (new `evidence_id`s + `fingerprint_sha256` change + canonical-schema
ADR) nor a second text detector is justified. The 38.2% figure in
`page_text.py` is an inherited source-project measurement, not this repo's
baseline. Reproduce with `.tmp/ocrbench/page_text_coverage.py`.

### Relation-pair contract and gold standard

ADR 0001 is accepted but its tables are not applied. Next step is the
`label_anchor` index in Extract, then the pair write path; pilot annotations
cover five documents / 36 records, no held-out split yet.
`docs/adr/0001-relation-pair-contract.md`, `docs/plan-gold-standard.md`.

### Headerless grade tables (closed 2026-11-26)

`KR20250121245A` (p35) and `WO2025163462A1` (p53, p55) print potency as a
grade letter beside the compound number and define the grades in a page legend
(`A: IC50 < 500 nM, ...`). The OCR damaged the header row (`| 京 | (1) |`), so
the table named no endpoint and every reading in it was lost. `tables.py` now
accepts a legend-named endpoint for a two-column table whose value cells are
mostly legend symbols (`_graded_table_metric`), keeps a damaged header row out
of the data while folding a genuine first reading back in (`header_is_data`),
and abstains per row on a cell that is no legend symbol. Measured: KR 12 and
WO 20 readings now read; the two documents previously yielded 0.

### Activity phases

Phase A (readings as SQL rows) is implemented. PDF ingestion has one entry:
the workspace Import route (`POST /api/v1/library/documents/import`) or the
agent's path-based `import_pdf` capability, both using
`service/use_cases/documents/importing.py`. The SAR surface is read-only:
`GET /api/v1/sar/{doc_id}/csv` exports attributed structure/activity rows as
long-format CSV, and `GET /api/v1/sar/{doc_id}/status` reports readiness.
`mbforge -i paper.pdf -o paper-sar.csv`
runs the same pipeline from the CLI (using a running backend's worker when
present, otherwise its own), and accepts the same metric/target filters.
`include_unmeasured` is opt-in, and unattributed readings remain outside the
pair table rather than being paired with a blank structure. Phase B (compute layer) and Phase C (SAR matrix,
synthesis suggestions) are recorded with preconditions and are not scheduled:
`docs/plan-activity-extraction.md`.

### Backlog moved out of the agent ledger (2026-11-16)

These were live threads in `agent/.pi-agent/WORK_STATE.json`; they are backlog,
not research in progress, so the ledger entries are closed and the content lives
here.

- **Label OCR batching** — `ocr.labels` is 78.2 s of a 102.3 s wall (746 calls of
  ~803 crops). Try `moldet.ocr_mode="daemon"` first, then a per-page label canvas
  (one det + batched rec). Accept only a >13% median drop with an unchanged
  `fingerprint_sha256` over 2 repeats (`scripts/bench_extract.py --compare
  .tmp/bench-1116-final.json`).
- **Idle-GPU control run** — the 102.3 s baseline was taken while the desktop held
  the GPU (SM clock median 780 of 1785 MHz, peak 61 °C, no thermal throttle), so
  neither wall nor clock is known to be the machine limit. One A/B with the GPU
  consumers closed, 2 repeats each.
- **Four defect classes left in the new corpus** (162 readings, 2 bound): a unit
  printed in the value cell (fixed 2026-11-16), transposed/continued tables taking
  the number column as a value column, inline `Structure` columns that need
  per-row binding, qualitative legends polluted by the neighbouring table's text.
- **Corpus expansion** — 17 MRGPRX2 documents covering 11 of 13 families; the two
  left are 856 and 839 pages, plus 18 single-file candidates (49–555 pages).
- **Generalization check on the 5 diversity samples** (JP/KR/TW/US/WO): only the
  JP one has a text layer, so score no-ground-truth signals — empty-region rate,
  row/region shape, Exact Mass self-consistency, and whether Patent finds the
  examples and readings.
- **PPv6 marker/roman/unit signals** — quantified for Indra (93.6% / 100% / 66%)
  but not yet for PPv6 at the current operating point.
- **`enrich_ocr_labels` no-position fallback** — when a page's reader reports no
  label positions at all, naming still falls back to each crop's own primary read,
  so two drawings carrying one number can both be named. Either refuse to name in
  that case or refuse only on collision; first measure how often real pages report
  no positions.

### Smaller items

- `/endpoint`: no single-endpoint detail view, no discovery retry, provider
  `name` is the raw id; cancel is silent.
- `docs/wiki/patent-extraction-forms.md` and
  `docs/wiki/activity-association.md` are the current form/association maps.

## Recent decisions (2026-12-04)

- **Molecules are attributed to printed sections by reading order.** The PDF
  overlay assigns each molecule evidence row the section of the last heading at
  or before it in canonical `source_evidence` order (page, reading order, bbox),
  and returns it as `section_id` on the detection. No detachment: structures on
  summary/claim pages before the first heading stay unassigned, and every
  per-kind section (example, preparation, assay) is eligible. The PDF contents
  tab counts the example sections' structures from those ids. The sections
  themselves still split at printed example headings; the attribution is
  read-time geometry, not a new persisted column.
- **The review center decides directly.** `POST /api/v1/review/decide` accepts
  one `kind` + `item_id` + `confirm|reject` (+ optional `reason`/`choice`) from
  the selected queue item and calls the same `review_queue.decide_items` use case
  as the `decide_review` capability, so every per-kind effect (SMILES
  correction, AI proposal application, unbound-reading binding) is unchanged.
  A `designation_unbound` confirmation requires a candidate `mol_id`; the page
  offers the item's candidates. The "Handle in conversation" button navigates to
  `/agent` with a draft naming the item, and the conversation path still asks
  the person before calling `decide_review`. The 2026-11-21 removal of
  `/review/decide` is superseded for this single-item route; `/decide-filtered`
  and `/clear` stay gone.
- **The agent has one durable conversation.** `ConversationStore` keeps
  `{library_root}/agent/conversation.json`; the host migrates the newest
  non-empty legacy `agent/sessions/` file once and archives the rest. The
  `sessions` tool, session list/switch and prefix loading are removed. The turn
  loop persists the compacted model history, so a perpetual conversation does
  not rewrite an unbounded file; `events.jsonl` remains the UI replay. Subagent
  and research workers use temporary conversations; independent `subagent`
  calls in one model step run concurrently, and `research` remains the library
  fan-out path.
- **The workspace imports PDFs directly.** `POST /api/v1/library/documents/import`
  (multipart) streams the bytes into `.mbforge/uploads`, registers the document
  through the same `LibraryStore` content-addressed path the CLI uses, and honors
  `ingest.auto_enqueue_on_import`; the workspace toolbar button is its only
  caller. The agent capability `import_pdf` still takes a library path and shares
  the `documents/importing.py` use case; the SAR surface is read-only
  (`GET /api/v1/sar/{doc_id}/status|csv`). Upload streaming lives in
  `api/http/_pdf_upload.py`.
- **The main agent can delegate to a read-only subagent.** The `subagent` tool
  runs one self-contained task in a fresh PydanticAI context with read-only
  library capabilities and/or read-only repository tools (`library` / `repo` /
  `both`), no recursion, human channel, state tools or writes; only a bounded
  answer returns, and child `[[ev:eN]]` handles are rewritten to full evidence
  ids. Presets load from `{library_root}/agent/subagents.json` (a bare list or
  `{"subagents": [...]}`) and override built-ins by name; the file is read when
  the toolset is built. Live phase/tool progress travels as `subagent` events
  keyed by the parent `call_id`, so the existing tool row shows steps without
  creating a second transcript or putting child messages in the model context.
  `research` remains the parallel library-question path.
- **Document deletion reaps residue.** `LibraryStore.delete_documents` now
  sweeps rows whose `doc_id` is absent from `documents` after removing the
  requested documents: jobs/logs, anchors, geometry, relation pairs, evidence,
  readings, review items and patent state, plus molecules whose `source_doc` is
  gone and that no detection claims. Manually created molecules (`source_doc`
  NULL or empty) and the review audit survive. `python -m mbforge cleanup
  [--json]` runs the same idempotent sweep when a library already has no
  document rows to delete.

## Recent decisions (2026-12-02)

- **Inline drawings are masked out of body text, not just tables.** A paragraph
  that prints a substituent as a drawing between its commas was read with the
  drawing's atom labels joined into the prose, and the drawing itself left no
  trace in `document.md`. `parse._fill_text` now hands the page's molecule boxes
  to `page_text.read_text_in_boxes`, which blanks them **before** detection and
  puts a `[MOL:n]` token back at the drawing's place; Markdown resolves the token
  to `<!-- molecule evidence=ID -->` and suppresses that molecule's separate
  esmiles block. Ownership and numbering live in one module
  (`service/pipeline/layout/inline_molecules.py`) called by both ends, numbered
  **per page** because a paragraph spans regions. Masking is pixel-level on
  purpose: RapidOCR merges a glyph into the prose line sharing its baseline
  (`CN120329282A` p27 read `…-CH3、HN=`), so line-centre filtering keeps half the
  noise. Regions containing a drawing are ordered by row (vertical overlap) then
  x — a drawing is taller than a text line, so the raster `(top, left)` sort
  lifted it above the prose beside it and, on `CN120943813A` p46 `[0184]`, read
  the sentence out of order. Measured over 6 pages / 5 documents: 23 inline
  drawings, all real (CN/TW front pages print the representative formula), none
  previously recognized. `[0184]` now reads as a correct sentence; `[0061]`'s
  `mv ww HN=S` / `O` are gone. **Known limit**: MolDet's box can under-cover a
  drawing's ink, so a fragment outside it still reaches the prose (`CH3、` →
  `CH{`, a stray `è`). That is detector accuracy, not the mask; no padding
  constant was invented for it. Table `[MOL:n]` numbering is untouched and the
  Patent table binder still scopes by `kind='tab'`. **A reingest is required to
  see this on existing documents**; `fingerprint_sha256` and the binding baseline
  change for the affected pages.

- **The agent moved into Python and targets the web.** The old `agent/` Node
  package was deleted after migrating its durable state. PydanticAI owns the
  provider transport, tool loop, streaming events, retries, steering/cancel and
  message history (`service/agent/runtime.py`, `foundation/llm/model.py`); the
  workbench translation stays in `service/agent/engine.py` and
  `server/agent_host/python_agent.py`, which mints the `contracts.agent`
  envelope and persists `{library_root}/agent/events.jsonl`. The browser is the
  only surface; there is no second process and no terminal agent.
- **Model profiles are frontend-owned.** Settings → Models lists/adds/edits/
  tests/deletes OpenAI-compatible endpoints at `/api/v1/settings/llm`; keys are
  never returned. `AppConfig.llm_profiles` + `llm_active_id` are canonical and
  legacy `settings.llm` mirrors the active profile. A save on an idle host
  rebuilds the PydanticAI engine in place; a save during a turn applies after it
  settles. The add/edit form fills provider/base URL/model/limits from
  `models.dev/api.json`, cached at `library/cache/models-dev.json`; a failed
  refresh falls back to stale cache and manual entry. The 2026-11-21 "display
  surface only" decision still applies to library operations.
- **Special designs were ported with their existing formats, not reinvented.**
  Memory keeps the pi agent's hot/ephemeral/cold markdown layers and deterministic
  16-entry compaction (`service/agent/memory.py`); work state keeps its
  `WORK_STATE.json` schema and was migrated to
  `{library_root}/agent/work_state.json`; goals use the existing
  `GoalSnapshot`/`GoalCard` contract (`service/agent/goals.py`); skills moved to
  `docs/skills/` and are read lazily; sessions now store PydanticAI message
  history as JSON under `{library_root}/agent/sessions/`.
- **Tool surface**: the capability manifest compiles into PydanticAI
  `Tool.from_schema` tools (`service/agent/tools/capabilities.py`), plus local
  repository tools (`read`, `bash`, `edit`, `write`, `grep`, `find`, `ls`),
  `ask`, `memory`, `work_state`, `goal`, `skill`, `sessions` and `research`.
  Capability calls still go back through `/api/v1/capabilities/{name}`, so the
  token stays the only write gate. `research` runs 1-5 read-only workers on the
  same runtime with a filtered manifest.
- **Provider migration is complete**: the endpoint the retired pi CLI selected
  was written into `settings.llm` (`managed_by: "mbforge-agent"`), and the
  legacy `agent/.pi-agent` resolver was removed. `settings.llm` is the single
  source; `MBFORGE_LLM_*` remains a test override.

## Recent decisions (2026-11-21)

- **The workbench is a display surface; every operation is a CLI capability.**
  The frontend lost its whole write layer (import/upload, document delete and
  reingest menus, queue control, review decide/clear, molecule add/edit/bulk
  dialogs, evidence→molecule binding, detection drawing/correction and
  single-page re-detection, activity export) and the settings page was deleted
  outright, model management with it. `frontend/src` went 23.3k → 15.8k lines,
  `api/http` 3060 → 1344, and no `useMutation` remains. The PDF viewer keeps
  bbox highlight, evidence deep links, page jump and zoom; the per-page
  `canvas.toBlob` → data-URL pipeline went with detection, so rendering no
  longer encodes a PNG per page.
- **The human review gate moved into the conversation**: `decide_review`
  (mutating) wraps the existing `review_queue.decide_items` / `decide_filtered`,
  so a confirmed correction still writes the SMILES and a confirmed proposal
  still applies its payload. `items` and `scope` are mutually exclusive and a
  scope must name a kind, document or target kind — an unnarrowed batch would
  decide the whole queue and is refused. `agent/APPEND_SYSTEM.md` now tells the
  model to show the item, ask, and only then call it. `/review/decide`,
  `/decide-filtered` and `/clear` are gone; `clear_all_review_queue` with them.
- **Dead routes and their DTOs were deleted, not deprecated**: detection-cache,
  moldet, molparser, models, resource, settings, readiness, events/stream,
  pdf/render-pages, documents (list/delete/reingest/patent-analysis), activities,
  plus the write halves of library/pipeline/molecule/chem/review. 50 orphaned
  DTO classes went with them; `DetectionResult` moved into `dto/pdf.py`.
  `tests/unit/test_routers_smoke.py` now asserts the boundary itself: no
  PUT/PATCH/DELETE route is mounted and the removed operation paths stay absent.
  Diagnostics reads were kept — they are an operator surface the browser never
  called, not part of the workbench interaction.
- **Two bugs found on the way**: a capability input validator's `raise
  ValueError` put the exception object into the pydantic error context, which
  no JSON response can carry (`analyze_series` had the same latent crash) —
  `registry.invoke` now drops the context, keeping `loc`/`msg`, the only fields
  the CLI reads. And `/library/documents/{id}/file|markdown|report|patent-facts`
  passed `doc_id` straight to `LibraryLayout`, whose plain `ValueError` escaped
  as a 500; they now call `validate_doc_id` at the boundary.
- **Document facts are columns, not title prose**: `documents.language`,
  `has_text_layer`, `family_of` (guarded `ALTER` in `initialize()` for existing
  libraries, same pattern as the evidence columns). The card/row title is now
  just the publication number; the rest renders as Badge tags.
  `service/use_cases/documents/front_page.py` probes page 1 at the end of
  Extract: native text ≥ `moldet.text_page_char_threshold` → text layer, and a
  script census names the language; a **scan's language comes from its
  publication jurisdiction** (`KR`→ko, `TW`→zh-Hant, `IL`→he, …), because the
  Chinese-centric OCR turns Korean/English scanned front pages into stray Han
  glyphs — measured on 0e4e and 59f2, where an OCR census said `zh` for an
  English WO and a Korean KR. A Han census is refined to zh-Hans/zh-Hant by the
  same jurisdiction rule so a CN scan and a CN text-layer doc carry one tag.
  **Corrected 2026-11-28**: the jurisdiction rule is wrong when an office
  publishes a translation. `IL292693A` is stored as `he` by jurisdiction but is
  the English PCT national-phase text (86,278 Latin characters; 0 Hebrew beyond
  one title line) — so Extract now passes the body it just extracted and English
  function-word density (≥5 per 1000 chars) overrides the office guess. Measured
  over the 17-document library: English bodies 20.2–30.1, every CJK body ≤0.28,
  the Korean scan's garbled OCR 0.17 — >20× margin either side, so no scan can
  silently become `en`. A body too short to judge leaves the guess alone.
  `family_of` is not derived (needs priority keys — the patent-retrieval work);
  `scripts/backfill_document_facts.py` carried it over from the hand-written
  import titles and reduced those titles to the publication number (17 rows,
  idempotent: a second run changes 0).
- **Family detection is a default import step** (2026-11-28):
  `service/use_cases/documents/family.py` reads the printed application/priority
  numbers, and `LibraryStore.add_document` records them on
  `documents.family_keys` with the sibling publications in `documents.family_of`.
  Two properties make this the right first check rather than a patent-retrieval
  tool: the link is **digits**, so it survives a language the reader cannot read
  (KR20250121245A's Hangul is unreadable but its `10-2025-0012099` is exact), and
  only *application/priority* shapes are accepted — a publication number is
  never a key, because the ISR annex on a WO's last pages lists the family of
  the *cited* documents (WO2025002360A1 prints `IL 292693 A`; minting it would
  merge two unrelated inventions). Reproducing the corpus through this module
  gives 13 families over 30/54 documents, the measured page saving, and leaves
  WO2025002360A1 alone. Page 1 plus the last two pages are read, native text
  first; the import path never loads the OCR model (a request thread must not),
  so `Extract` re-runs it with `allow_ocr=True` for scans. Labels are symmetric
  by construction — a row imported alone is relabelled when its sibling lands —
  and a label naming a member the library never imported is kept rather than
  recomputed away. Measured on the corpus, the tail adds no *link* page 1 did not
  already give (10 tail keys over 9 documents, each either already on page 1 or
  another application's number); it is read to prove that, and for offices that
  print `(30)` at the end.
- **Retained but unexposed**: `molecule/recorrection.py` (batch recorrection,
  still covered by `tests/unit/services/test_recorrection_service.py`) and
  `foundation/config.update_settings` lost their last HTTP caller. Both are
  kept as Python APIs; exposing them is a capability decision, not a cleanup.
  **Open gap**: nothing writes `library_root` now except editing
  `settings.json` — the default `<source_root>/library` still auto-creates, so
  this only bites a custom root. A `configure_library` capability is the fix if
  that becomes a real need.

## Recent decisions (2026-11-16)

- **MolParser moved to MolParser-Mobile-V2** (`UniParser/MolParser-Mobile-V2`,
  catalog `local_name` changed so the downloaded V1 directory cannot shadow it,
  and the V1 weights directory was deleted from `library/models` — it is
  re-downloadable from ModelScope if a rollback is ever needed;
  `molparser` git pin → `aaf501d`, whose post-processing keeps `<r>0,1:…`
  multi-ring groups that the old `74a6892` silently dropped, verified on a
  synthetic 2.0 caption). The backend must pass `max_length=384` itself: the
  recognizer forwards it to `generate()`, overriding V2's own generation config,
  so the runtime default of 256 would truncate long E-SMILES tails silently.
  Measured on 120 `*`-bearing crops replayed through `parser_image`
  (`split_molecule_crop`): V1 119/120 and V2 119/120 still emit `*`, net
  conversion 0 both ways, 102/120 identical SMILES — **V2 does not shrink the
  2898-row wildcard bucket**, so those are drawings with real attachment points,
  not clipped crops or decode failures. V2 writes `<d>` where V1 wrote `<a>…:
  <dum>`; nothing in Python parses that tail, `parse_markush` uses the plain
  SMILES' `*` atoms, so the tag change is inert. On 60 clean crops V1 and V2
  agree on 42 and differ on 18 with no gold SMILES to arbitrate — the printed-mass
  referee could not decide (only 8/60 pages carried a usable mass token, and 7
  matched both). No speed change (120 crops: 6.99 s each).
- **Polymers are out of scope**: `postprocess_caption` reports `sru`
  (whole-molecule repeat) as a flag independent of `markush`, and MBForge drops
  it in `_result_from_caption` on purpose. An SRU drawing still reaches
  `structure_role` through its `*` atoms and lands on `fragment`/`scaffold`, so
  the storage outcome is unchanged and no reader consumes the flag. Do not add
  a consumer or persist `sru` without a product decision, and note that keeping
  it would also require `normalization._structure_fields` to stop gating the
  E-SMILES tail on `markush` alone.
- **Flow simplification**: dead MS label recovery + markdown re-export barrel
  deleted (`≈660` lines, one import cycle); one label resolver; one run per
  document (`IMPORT_STAGES`); reingest does **not** carry human/agent
  adjudications (the carry table was removed 2026-11-28; a re-publish keeps
  links, a pipeline clear does not).
- **Label OCR race fixed**: `crop_processor` no longer reads `crop.ocr_slot`
  before the label-OCR callback, so a name cannot depend on pool timing.
- **`/endpoint`**: several sources coexist under the `custom` namespace
  (`custom`, `custom-<host>`), the wizard accepts pasted operation URLs and
  asks one profile confirmation, the key prompt is masked, and
  `/endpoint model remove <id> [model]` drops one model profile.
- **Units printed inside the value cell are no longer dropped**: a cell reading
  `20.76 μM` arrived with an empty unit column, so `normalize_activity_measurement`
  returned no `unit_canonical` *and* no `value_canonical` — the document stated a
  unit that never reached the store. `_unit_printed_in_value` lifts a trailing
  token only when it is one of the known units, so `5 of 10` / `40 mg/kg` / a bare
  `2.5` stay unitless (the existing contract) while `20.76 μM`, `1.5 μM (n=3)` and
  `85.2%` now canonicalize. Test: `test_a_unit_printed_in_the_value_cell_is_honoured_not_dropped`.
- **Workflow records are consolidated instead of re-learned**: `work_state` held
  four copies of the label-OCR experiment, three of the idle-GPU re-measure and two
  of the six-document reingest decision; each group is now one thread (merged in
  place, the copies closed — check `status` in
  `agent/.pi-agent/WORK_STATE.json`, which is the only authority for counts; this
  file quotes none, because every count written here has gone stale within a day
  once the goal review appends its own follow-ups). The repeated procedure is now
  `agent/skills/pipeline-change/SKILL.md`: evidence → defect → lowest-layer fix →
  one boundary test → measured verification (noise floor, fingerprint gate) →
  re-extract table → reporting contract, plus where each kind of record is
  archived so the next session does not re-open the same thread.
- **Workbench links check the backend at click time**: the terminal opens an
  OSC 8 link itself, so `runtime/linkGateway.ts` renders each workbench URL as a
  loopback `127.0.0.1:<ephemeral>/go?u=…&s=…` request the CLI answers —
  HMAC-verified, limited to the frontend origin and workbench routes, probing
  `/api/v1/capabilities` and starting the backend through the same path
  `backend_control` uses. A failed start answers 503 with the reason and the
  direct link; the listener is loopback-only and `unref`'d. Trade-off: a gateway
  URL lives only as long as the CLI that printed it.
- **CLI startup replaces a backend older than the code**: `ensureFreshBackend`
  (`agent/src/runtime/backendControl.ts`) runs before pi spawns. It reads the
  app process's `started_at` from the capability manifest (the library root
  comes from the manifest's `token_path`) and compares it with the newest mtime
  under `src` plus `pyproject.toml`/`uv.lock`; `__pycache__` and `*.egg-info`
  are excluded, or a running pipeline / an install would force a restart every
  launch. A stale backend is stopped and started again even when `dev:all` or a
  manual run started it — the launcher then owns it — but a `processing` row in
  `/api/v1/pipeline/queue` keeps it alive and prints the reason instead.
  `MBFORGE_AGENT_RELOAD_BACKEND=off|force` overrides. `backend_control` and the
  click-time link gateway keep the old strict ownership: neither restarts a
  backend mid-session. Test:
  `startup replaces a backend older than the code, and keeps a current or busy one`.
- **CLI startup also serves the workbench**: `runtime/frontendControl.ts` starts
  `frontend/node_modules/vite/bin/vite.js` on the address `frontendAddress()`
  returns, now the single source `ui/citations.ts` renders links from. Before
  this, links named 5173 while nothing started it, and the click-time gateway
  only recovers the backend — so a citation landed on a dead page. Vite binds
  `MBFORGE_FRONTEND_HOST`/`PORT` and proxies `/api` to
  `MBFORGE_BACKEND_HOST`/`PORT`, so the launcher passes both pairs; `strictPort`
  in `vite.config.ts` keeps it from drifting to 5174. Identification is the
  workbench's own `<title>`: another project's Vite on 5173 is `occupied` and is
  never killed, and a workbench already answering is reused because HMR keeps it
  current (no freshness restart, unlike the backend). Opt out with
  `MBFORGE_AGENT_START_FRONTEND=0`, or with `MBFORGE_FRONTEND_URL` for a build
  served from the API port. Trade-off: the server dies with the CLI that spawned
  it, so a second session that reused it loses its links when the first exits.
  Test: `the launcher serves the workbench on the link address, reuses its own,
  and leaves a foreign server alone`.
- **Agent source layout**: `agent/src/` is `tools/` (pi tool/command
  registration), `ui/` (rendering), `runtime/` (stores, queues, processes,
  learning); only `extension.ts` sits at the root because the launcher loads
  `dist/extension.js`.

## Environment rules that cost time

- Editing `src/` does not reload a running backend. Restart it with
  `lifecycle_control` once the queue is idle; restarting during a run cancels
  in-flight work.
- `submit_extraction` on a document that already has evidence fails closed
  (immutable batch); use `reingest_document`. Adjudications now survive it;
  review items are still re-derived.
- **Jobs are the document's pipeline state**: one `jobs` row per processing
  generation, at most one live (`pending`/`processing`/`finalizing`) row per
  document via a partial unique index. `jobs.start_stage` selects the stage
  suffix; `jobs.stage` is progress; `jobs.id` is the fencing token. Retry
  creates a new job from the failed stage; re-enqueue cancels the live job and
  starts a new one. `documents.current_job_id` is the projection pointer.
- Finalization writes `report.json` and promotes staging before publishing
  `ready`; a crash between them leaves the job `finalizing`, and startup retries
  it. Stage logs live in `job_logs`.
- Inference is process-wide: `InferenceService` batches MolParser/MolDet across
  jobs with bounded queues; OCR/table/layout remain counted serial calls.
- Verify with `uv run ruff check src tests` and
  `uv run pytest tests/unit -q`; backend tests must not need weights or network.

## Docs map

- Pipeline contract: `docs/wiki/pipeline.md`
- Architecture: `docs/wiki/architecture.md`
- OCR engine measurements: `docs/ocr-selection.md`
- Patent forms: `docs/wiki/patent-extraction-forms.md`,
  association: `docs/wiki/activity-association.md`, layout rules:
  `docs/wiki/patent-layout-rules.md`
- Binding evidence log: `docs/rsi-evidence.md`; unsupported class:
  `docs/known-limitations.md`
- Patent families: **detected at import by default**
  (`service/use_cases/documents/family.py` → `documents.family_keys` /
  `family_of`), documented in `docs/family-duplicate-detection.md` (page-1
  priority keys reach 30% page savings; image hashing does not work).
- Patent retrieval: skill `docs/skills/patent-retrieval/SKILL.md` with
  `scripts/patent_search.py` (EPO OPS query + DOCDB family collapse),
  `docs/skills/patent-retrieval/family_keys.py` (offline pre-import check) and
  `docs/skills/patent-retrieval/corpus_terms.py` (CPC/applicant/assay terms
  derived from a corpus' own front pages)
- Plans: `docs/plan-activity-extraction.md`, `docs/plan-gold-standard.md`,
  `docs/adr/0001-relation-pair-contract.md`,
  `docs/plan-source-layout-reorganization.md`,
  `docs/plan-capability-platform.md`, `docs/plan-slanet-1m-table-parser.md`
