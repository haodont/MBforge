# Data-flow optimization plan

Status: **in progress** (2026-12-01). Source audit: `docs/wiki/data-flow.md` §7
(R1–R12). This file is the execution plan; update the checkboxes and notes as
each level lands.

## Goal

Remove duplicated work and competing implementations in the write/read flow
without changing product behaviour. Each level is independently shippable and
verified before the next starts.

## Order and rationale

| Level | Items | Risk | Why this order |
| --- | --- | --- | --- |
| L0 | R5, R4, R8 | low | pure query/caller consolidation; no output change |
| L1 | R1 | medium | biggest repeated computation; needs a staging cache and a validity fence |
| L2 | R2 | medium-high | one table-token identity contract across Extract/Patent |
| L3 | R3 | high | one label-ownership algorithm; keep caption/spelling periphery |
| L4 | R12, R6 | medium | write atomicity and single-writer split at attempt boundaries |
| — | R7, R9, R10, R11 | none | accepted authority/projection duplication; no code change |

## L0 — safe consolidation

- [x] **R5** Merge `molecules.evidence.list_molecule_evidence` and
  `evidence_for_molecules` into one `molecule_evidence(root, *, mol_ids=(), canonicals=())`.
  Keep the exact SQL semantics of both call shapes:
  - only `canonicals`: `m.canonical_smiles IN (...) OR md.mol_id IN (...)`.
  - only `mol_ids`: `md.mol_id IN (...)`.
  - both: `md.mol_id IN (mol_ids) OR m.canonical_smiles IN (canonicals)`.
  Update `ports/repositories.py::MoleculeRepository`, the two callers
  (`use_cases/molecule/queries.py`, `use_cases/molecule/recorrection.py`), and
  delete the two old functions.
- [x] **R4** Delete the Patent-stage `load_detections` fallback: every non-root
  stage is hydrated by the runner, so `ctx.candidates` is already the SQL
  reconstruction. Keep `load_detections` itself (used by the facts read side).
- [x] **R8** Verify every `documents.status` write goes through one terminal
  helper (`worker._set_document_status` / `queue.finalize_attempt`); if a second
  writer exists, route it through the same function. No new status field.

Verification: `tests/unit/services`, `tests/unit/pipeline`,
`tests/unit/capabilities`, `tests/unit/routers`, `ruff check src`.

## L1 — candidate cache (R1)

Problem: one attempt builds normalized candidates three times — Extract, then
Markdown hydration, then Patent hydration (RDKit normalization + correction each
time).

Design:

- New `service/pipeline/artifacts/candidate_cache.py`:
  - `save_candidate_cache(staging_dir, doc_id, evidence, candidates)`;
  - `load_candidate_cache(staging_dir, doc_id, evidence) -> list[Molecule] | None`.
- Cache file: `storage/{doc_id}/.staging/_candidates.json`, written atomically
  with `artifacts/json_io.write_json_atomic`.
- Payload: `doc_id`, `evidence_fingerprint` (SHA-256 of the evidence id list),
  and per candidate `{molecule: Molecule.to_dict(), detections: [DetectionSource]}`.
  `Molecule.from_dict` does not restore detections, so they are stored beside it
  and re-attached after load.
- Writer: `ExtractStage` after `_candidates_from_evidence` + role classification.
- Reader: `hydrate_context_from_evidence` when `ctx.candidates` is empty and
  evidence matches; on miss, build as today **and write the cache** so the next
  stage reuses it.
- Validity fence: same `doc_id` + same evidence fingerprint. A new attempt clears
  staging at enqueue, so a stale cache cannot cross attempts; a retry inside one
  attempt keeps the same evidence.
- `staging/` is already per document and cleared by `enqueue`; no new cleanup
  path. The cache is not promoted (not evidence), and is removed with staging.

Verification:

- New test in `tests/unit/pipeline/test_stage_artifacts.py`: a cached candidate
  with a sentinel property survives hydration without a second reconstruction,
  and an evidence-fingerprint mismatch is rejected by the cache loader (so the
  next hydration rebuilds from SQL).
- Existing pipeline tests must stay green (Extract/Markdown/Patent output).

Rollback: delete the cache module + two call sites; hydration falls back to the
current rebuild.

## L2 — one table-token identity contract (R2)

**Prerequisite found during L0/L1**: Patent only has table bbox, text and
molecule bboxes in SQL; the per-cell `molecule_cells` payload that Extract uses
never reaches SQL. Unifying the resolver therefore needs a persisted
token→(label, mol_id, evidence_id) map (new evidence payload field or sidecar
checkpoint). Do not replace the bbox fallback before that map exists.

Problem: `[MOL:n]` is resolved in two places with different rules:

1. Extract: `artifacts/table_molecule_cells.resolve_table_molecule_tokens`
   replaces a token with the crop label before evidence is minted.
2. Patent: `patent/table_structure_cells.bind_table_rows` +
   `patent_stage._bind_table_structure_cells` maps tokens to molecules by table
   bbox and token order.

Plan:

- Define one resolver contract: token → `{label, mol_id, evidence_id}` at the
  point where both identities exist (Extract has crops + labels; Patent has
  bbox-ordered drawings).
- Extract writes the resolved mapping into the table evidence row's payload or a
  sidecar consumed by Patent; Patent stops re-deriving when the mapping is
  present and keeps the ordered-bbox path only as an explicit fallback with a
  logged reason.
- One module owns token parsing (`[MOL:n]`) and row/cell splitting.

Verification: table-cell tests (`test_table_structure_cells`,
`test_stage_artifacts`, patent stage fixtures) plus a case where a label was
read and a case where only bbox order identifies the drawing.

## L3 — one label-ownership engine (R3)

**Gate**: this changes which drawing owns a printed number on dense pages.
Land it only with a before/after run over the binding corpus (94dd/8cb5/44b8/
5a28) and the measured attribution table, not just unit tests.

Problem: crop reads use `label_assignment.assign_labels` (convention + contest);
page text uses `text_label_assignment.assign_text_labels` (head/foot bands +
greedy). Both decide "which drawing owns this printed number".

Plan:

- Keep `assign_labels` as the single ownership/contest core.
- Feed page-text designations as `LabelRead(text, bbox, confidence, source)` so
  the convention/claim/ambiguity rules apply to both sources.
- Keep `page_designations` (caption/letterless-series/spelling) as a pure
  adapter; keep `drawing_labels` precedence `repeated_print → page_text →
  caption_lexicon`.
- Remove the greedy pair matcher once the adapter is covered by tests.

Verification: `test_label_assignment`, `test_text_label_assignment`,
`test_caption_name_refinement`, patent extraction fixtures; add one regression
where the two engines previously disagreed on the same page.

## L4 — write atomicity and single writer

- [ ] **R12** Write `document.md` into `.staging/` in the Markdown stage and
  promote it in `_write_final_report` together with crops, so a failed attempt
  cannot publish a new markdown over old facts. Reads fall back to the previous
  canonical file until promotion.
- [ ] **R6** Split Patent's molecule write: persist only structures Patent
  created (mass recovery/promotion), and update activity/attribution for
  structures Extract already wrote. Requires an existence check per candidate
  and keeps `persist_candidates_in_transaction` for the delta.

Verification: failure-in-Patent test sees old markdown + old facts; normal run
sees both new; activity updates still land on Extract-written rows.

## Accepted duplication (no action)

- **R7** readings in `measurements` + snapshot payload + `patent_facts.json`:
  authority + committed snapshot + rebuildable projection. Reads pick one:
  activity queries → table; facts → snapshot.
- **R9** `source_evidence` vs `molecule_detections`: canonical evidence vs
  location mirror, joined by `evidence_id`.
- **R10** run views: queue-node grouping is the only implementation; no second
  attempt-state store.
- **R11** `BoundStore`: adapter only; the protocol remains the type boundary.

## Progress log

- 2026-12-01: plan created.
- 2026-12-01: **L0 done** — evidence queries merged into
  `db/molecules/evidence.py::molecule_evidence`; Patent `load_detections`
  fallback removed; document status writers audited (queue/worker only).
  Verification: `tests/unit/services tests/unit/pipeline
  tests/unit/capabilities` → 346 passed.
- 2026-12-01: remaining L2–L4 recorded as open items in
  `TODO/INDEX.md` § “Data-flow optimization — remaining”; accepted duplication
  (R7/R9/R10/R11) noted there too.
- 2026-12-01: **L1 done** — `artifacts/candidate_cache.py` caches normalized
  candidates in `storage/{doc_id}/.staging/_candidates.json`, keyed by
  `doc_id` + evidence-id fingerprint. Extract writes it; hydration loads it and
  falls back to the SQL rebuild (then writes the cache). Verification: pipeline
  cache test + `tests/unit/pipeline tests/unit/services
  tests/unit/capabilities` → 346 passed.
- 2026-12-01: remaining L2–L4 recorded as open items in
  `TODO/INDEX.md` § “Data-flow optimization — remaining”; accepted duplication
  (R7/R9/R10/R11) noted there too.
