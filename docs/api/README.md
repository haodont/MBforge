# HTTP API

FastAPI routes live under `src/mbforge/api/http/` and are mounted by
`src/mbforge/server/app.py`. Request and response models live in
`src/mbforge/service/dto/`.

Routes resolve `library_root` through the service use cases. They do not
construct SQLite managers or access storage modules directly. The running
OpenAPI document remains available from the local FastAPI server at
`/docs`.

The mounted surface is reads plus `/api/v1/capabilities` (manifest, guide,
invoke); no `PUT`/`PATCH`/`DELETE` route exists. Call the read-only
`get_api_surface` capability for the live routes and their request-model
fields instead of guessing a route or payload.
## PDF to structure-activity CSV

Registration and export are separate. A PDF enters the library through the
workspace Import button (`POST /api/v1/library/documents/import`, multipart) or
the agent's `import_pdf` capability (a path already inside the library); both
share one importer and then run the normal Extract -> Markdown -> Patent job.

The SAR router is read-only:

```text
GET /api/v1/sar/{doc_id}/status
GET /api/v1/sar/{doc_id}/csv?metric=IC50&target=MRGPRX2&include_unmeasured=false
```

The CSV response carries `Content-Disposition: attachment;
filename="<stem>-sar.csv"` plus `X-MBForge-Rows`, `X-MBForge-Molecules` and
`X-MBForge-Unmeasured` headers. A document that has not finished returns `409`,
as does a failed or cancelled run.

The CSV has one row per attributed `(structure, reading)` pair. A structure
with several readings repeats its SMILES; a reading with no structure is not
invented as a pair. `include_unmeasured=true` adds one row per in-scope
structure with blank activity columns. The stable columns are:

```text
doc_id, structure_doc_id, mol_id, compound, smiles, esmiles,
metric, target, species, assay_type, assay_description,
value, unit, operator, value_original, unit_original, value_text,
page, table_idx, row_idx,
structure_evidence_id, structure_page, structure_bbox, mass_check,
structure_role, molecule_review_status, activity_review_status,
attribution_method, attribution_confidence, attribution_review_status,
activity_evidence_ids
```

`doc_id` is the reading/document scope; `structure_doc_id` is the drawing's
source document (they can differ when a related document supplies the
structure). `value`/`unit` use the canonical scale and `value_original`/
`unit_original` retain the printed scale. Evidence ids are semicolon-separated.
The CSV is UTF-8 with BOM. Only source-authored text receives an apostrophe
prefix when it starts with a spreadsheet formula marker; the `operator` column
is preserved verbatim.
