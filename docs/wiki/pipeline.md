# Pipeline contract

The registered pipeline is:

```text
Extract ─> Markdown ─> Patent
```

Extract is the single producer: the layout/text/table producer and the molecule
pass (MolDet + MolParser) both run inside it, and it mints and persists the
canonical `SourceEvidence` rows in `{library_root}/library.db` itself.
Within a table region, the OpenCV reader uses a drawn horizontal/vertical rule
grid when present; a borderless table rebuilds its printed rows from OCR line
geometry. Both paths mask molecule cells before OCR and write `[MOL:n]` tokens
into the owning cell.
A table that continues on the next page is a logical table in Markdown: the
first fragment supplies the header, later fragments contribute data rows, and
the rendered block carries every fragment's evidence id. The SQL
`SourceEvidence` rows remain page-local and are never merged.
SQL is the only evidence store — there is no branch artifact — and crops are
staged in `storage/{doc_id}/.staging/` then promoted into
`storage/{doc_id}/crops/` only after every stage succeeds. Downstream artifacts
retain `evidence_ids` rather than duplicating evidence payloads.

Markdown enriches the readable document representation from the SQL evidence.
Patent extracts document-local facts and associations from the same evidence and
publishes the unified facts artifact. The read-only document catalog
(`get_document_tree`) is derived from those facts plus SQL evidence, cached at
`storage/{doc_id}/document_tree.json`, and rebuilt whenever the committed facts
revision changes; it is a navigation projection, not another evidence store.
Link and Persist are not registered and are not part of the active runner.

Stage names, dependencies, results, and machine-readable error codes are
defined in `src/mbforge/service/pipeline/stage.py`. Queue terminal states
are defined once in `src/mbforge/foundation/queue_contract.py`.

## Document lifecycle and workspace visibility

`documents.status` records where a document stands relative to processing, and
the workspace listing is gated on it:

| status | meaning | shown in workspace |
| --- | --- | --- |
| `pending` | bytes registered, no job has produced an outcome | no |
| `ready` | every stage succeeded and the run published its output | yes |
| `error` | a stage failed, or finalization could not publish the output | yes |

`POST /api/v1/library/import` registers the document and schedules its job
in the same request (unless `ingest.auto_enqueue_on_import` is false), returning
the `doc_id` and `job_id`. A job row runs the `extract → markdown → patent`
suffix in one worker thread; `jobs.stage` is progress, not a queue node. The
document is listed as soon as it is imported, and the queue page is the place
to watch progress, read logs, and retry.

The worker writes the terminal status; the event sink only updates
`jobs.stage`/`job_logs`:

- job completion → `ready` when the job suffix includes `patent`, otherwise
  `extracted`
- stage or finalization failure → `error`; a crash during finalization leaves
  the job `finalizing` and startup retries report/promote
- cancellation → `pending` (no outcome exists; the document stays visible as
  "待处理")

Import runs the whole pipeline, Extract → Markdown → Patent: the document is
listed as soon as it is imported (resting at `pending`, shown as "待处理") and
becomes `ready` when the job finishes. A `patent`-only job is still available to
re-derive the facts after the evidence changed; it rebuilds its context from the
SQL `source_evidence` rows Extract wrote.

`VISIBLE_DOCUMENT_STATUSES` in `src/mbforge/domain/document.py` names the
visible statuses (`pending`, `extracted`, `ready`, `error`); the document
listing, `doc_count`, and collection counts all filter on it so no count
advertises a document the user cannot see. Deleting a queue task discards that
run's results and returns the document to `pending`; only deleting the document
itself removes its source PDF.

Model loading is lazy. Tests use mocked or unavailable model capabilities and
must not download weights or require a GPU.
