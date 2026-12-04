# Gold relation-pair set

This directory holds the machine-readable side of the
[gold-standard protocol](../../docs/plan-gold-standard.md). The protocol is the
authority; the files here are its executable form.

| File | Purpose |
|---|---|
| `schema.json` | JSON Schema for one gold record, v1 and v2 |
| `manifest.json` | Development corpus metadata, rendering class and strata |
| `validate.py` | Structural + semantic validator (stdlib only) |
| `evaluate.py` | Pair, component and coverage evaluator for gold vs predictions |
| `export_silver.py` | Export Patent-facts activity candidates for annotation (never gold) |
| `annotate.py` | Candidate-level page-image annotator; writes per-annotator decisions |
| `page_annotate.py` | Page workbench: add missing pairs, select evidence, link structures |
| `adjudicate.py` | Compare two annotation passes and resolve disagreements |
| `annotations/*.jsonl` | Annotation records, one per line; pilot records are assistant drafts until adjudicated |
| [Pilot report](../../docs/qa/gold-pilot-cn121270515a-20261023.md) | First annotation pass, findings and open adjudications |

## Rules

- The page image is the source of truth. OCR text is evidence, not truth.
- A record identifies its document by `doc_id` and, in schema v2, the full
  `sha256`. PDFs are never committed to this repository.
- Silver candidates are pipeline output. They are not gold and must not be
  scored as if they were.
- `gold_status` is `present`, `absent` or `insufficient_evidence`. `absent`
  records are only valid on pages marked `page_annotation: "exhaustive"`.
- Precision is computed only on exhaustively annotated pages. Unmatched commits
  on targeted pages are `unjudged`, never false positives.
- `present` records require a subject or object, at least one evidence id and
  `geometry_complete: true`.
- Corrections append a new record with `annotation.version` and
  `annotation.supersedes`; they never edit the old record.

## Schema v2: activity measurements

Schema v2 keeps the relation pair as the unit and adds an optional
`measurement` object for `relation_type: "measured_as"`:

```json
{
  "schema_version": 2,
  "doc": {"doc_id": "31fc2846", "sha256": "…64 hex…"},
  "anchor": {"kind": "table_cell", "key_space": "compound", "label_key": "11"},
  "subject": {"kind": "molecule", "smiles": "…", "identity_level": "exact_stereo"},
  "relation_type": "measured_as",
  "measurement": {
    "metric": "IC50",
    "value": {"raw_text": "<12 nM", "operator": "<", "canonical_value": 12, "canonical_unit": "nM"},
    "cell": {"page": 124, "table_idx": 0, "row_idx": 3, "col_idx": 2},
    "evidence_ids": ["…"]
  },
  "gold_status": "present"
}
```

`doc.doc_id` is the 8-character library id; `doc.sha256` is the full digest.
Schema v1 records (full digest in `doc.doc_id`, no measurement) remain valid.

## Validate

```bash
uv run python tests/gold/validate.py --check-manifest
uv run python tests/gold/validate.py --self-test
uv run python tests/gold/validate.py tests/gold/annotations/dev.jsonl
```

Exit code 0 means every record passed. The validator checks the JSON Schema's
core constraints plus the cross-field rules JSON Schema cannot express: bbox
ordering, key-space consistency, measurement/cell/evidence requirements,
gold-status requirements, document metadata agreement and unique ids.

## Silver candidates

```bash
uv run python tests/gold/export_silver.py \
    --library-root library \
    --out .tmp/gold-silver.jsonl
```

The export reads the committed Patent facts and the `molecules` table. It writes
one candidate per measurement with the printed anchor, activity cell, structure
(when linked) and the evidence ids the annotator needs. A candidate without a
linked structure is still exported with `"subject": null`; it is a linking task,
not a gold label. `--doc-id` and `--limit` narrow a pilot run.

## Human annotation (v2)

Export a pilot packet, then start one annotator per person:

```bash
uv run python tests/gold/export_silver.py --doc-id fbd7a293 \
    --out .tmp/gold-silver.jsonl
uv run python tests/gold/annotate.py --candidates .tmp/gold-silver.jsonl \
    --annotator A --work-dir .tmp/gold-annotation
```

Open the printed URL. The page shows the rendered PDF, anchor and structure
boxes, and the silver fields. The page image is the truth; correct the fields
before accepting. `Accept` requires structure bbox/evidence and measurement
cell evidence; if the page cannot supply them, use `Insufficient`.

Run the same command with `--annotator B` for the second pass. Each annotator
writes a self-contained state file under `--work-dir`; decisions are not
exported as gold until adjudication:

```bash
uv run python tests/gold/adjudicate.py \
    --work-dir .tmp/gold-annotation --a A --b B \
    --candidates .tmp/gold-silver.jsonl \
    --report .tmp/gold-disagreements.jsonl --resolve
```

`--resolve` asks `a/b/skip` for each disagreement and writes the merged
`tests/gold/annotations/activity.v2.jsonl`. If a disagreement needs a corrected
record rather than either submission, run `annotate.py --annotator C` and then
adjudicate against A.

To export a single annotator's state without an agreement pass (development
only):

```bash
uv run python tests/gold/annotate.py --work-dir .tmp/gold-annotation \
    --annotator A --export .tmp/activity.v2.jsonl
```
`--export` checks every accepted/absent/insufficient decision with
`validate.py` before writing.

### Page workbench: missing pairs and structure linking

The candidate form cannot add a pair the pipeline missed. Use the separate
page workbench for that:

```bash
uv run python tests/gold/page_annotate.py \
    --candidates .tmp/gold-silver.jsonl \
    --annotator A --work-dir .tmp/gold-pages
```

The workbench lists every evidence box on the page and every detection in the
document. Click `Use anchor` / `Use value` to copy a bbox and evidence id into
the selected pair, `Link` to copy a structure crop's SMILES/bbox/evidence, and
`New missing pair` to create a blank pair on that page. The page can then be
marked `exhaustive`; all pairs on it can be exported with:

```bash
uv run python tests/gold/page_annotate.py \
    --candidates .tmp/gold-silver.jsonl --annotator A \
    --work-dir .tmp/gold-pages \
    --export .tmp/activity.v2.pages.jsonl
```

Both annotators can use the page workbench. `adjudicate.py` reads manual pairs
from either state file, so the same A/B/`--resolve` flow covers added pairs.

## Evaluate

```bash
uv run python tests/gold/evaluate.py \
    --gold tests/gold/annotations/activity.v2.jsonl \
    --predictions .tmp/predictions.jsonl
```

A prediction is a JSON object with `doc`, `anchor`, `relation_type` and the
optional `subject`/`measurement`. It may carry a `prediction_id` instead of
`gold_id`. Matching is conjunctive: document, anchor (same evidence id or bbox
IoU >= 0.5), relation type, structure at the gold `identity_level`, and the
measurement when present. Unmatched predictions are false positives only on
`exhaustive` pages; on `targeted` pages they are `unjudged`.

## Current state

The manifest is a **development** corpus: all 13 documents were read while the
parsers were written, so they cannot also be the held-out proof. The held-out
split needs at least six new documents, including a granted `B`, a utility
model, an EP document and a Markush-heavy document. `family` is unassigned in
the manifest and must be assigned before the split.

The evaluator, v2 schema, annotator and adjudicator exist now. Human adjudication
of the pilot and an activity v2 annotation set are still pending. The v1 pilot
records remain valid and are not silently upgraded.

Five pilot annotations are checked in (36 records):

| File | Records | Layout |
|---|---:|---|
| `annotations/cn121270515a.pilot.jsonl` | 22 | Markush claims, claim 4 list, examples, activity table |
| `annotations/us20250206734a1.pilot.jsonl` | 6 | two-column examples, table split across pages |
| `annotations/il292693a.pilot.jsonl` | 4 | structure-column synthesis table |
| `annotations/cn120943813a.pilot.jsonl` | 3 | repeated (label, value) table, label-in-table/structure-below |
| `annotations/jp2023544789a.pilot.jsonl` | 1 | cross-page example, native Japanese text |

They are one annotator's drafts: every present record carries
`human_confirm: not_run`. The first-document findings are in the
[pilot report](../../docs/qa/gold-pilot-cn121270515a-20261023.md); the
cross-document layout rules are in
[patent layout rules](../../docs/wiki/patent-layout-rules.md). Human
adjudication and the held-out split are still pending.
