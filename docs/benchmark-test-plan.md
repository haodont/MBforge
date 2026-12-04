# MBForge paper benchmark and evaluation plan

- Status: draft for the chemistry / drug-discovery paper.
- Scope: end-to-end PDF → document-grounded structure–activity records, with
  fine-grained evidence and coarse pair projections.
- Primary user: a chemist or drug-discovery reader who wants auditable
  compound–activity facts from patents.

## 1. Claims to test

The paper should test five claims, not one aggregate score:

1. **Core E2E extraction**: the deterministic MBForge workflow — without an LLM
   agent — finds activity tables, reads cells, resolves identities and links
   structures from a patent PDF.
2. **Agent enhancement**: with the same core facts and tools, an optional
   DeepSeek/PI agent improves a defined subset (ambiguous tables, cross-page
   structures, unresolved links) at a measurable cost, without being required
   for the base result.
3. **Workflow advantage**: MBForge core, and core+agent, are compared with a
   generic PI Agent and a direct OCR+LLM baseline under the same PDF, OCR and
   tool budget.
4. **Component attribution**: gains come from table structure, structure
   recognition and deterministic linking; core ablations and oracle components
   show which part matters.
5. **Generalisation and practicality**: results hold across jurisdictions,
   languages, scanned/native PDFs and families; cost, latency, determinism and
   evidence coverage are acceptable.

The first claim is the release claim. The agent claim is separate; it must not
mask a weak core.

## 2. Related projects and positioning

| Project | Input / scope | Data or result | Relation to MBForge |
|---|---|---|---|
| **Doc2SAR / DocSAR-200** ([paper](https://arxiv.org/abs/2506.21625)) | PDF → SAR extraction; MLLM + domain tools | 200 documents; Table Recall 80.78% overall; 96-patent subset | Direct E2E comparator; use `DocSAR-Patent-96` for external validity |
| **PatSAR** ([paper](https://doi.org/10.1186/s12859-026-06587-w)) | Patent PDF → SAR table; prompt-only LLM workflow | 214 PARP patents, 8,226 expert SAR entities; P 99.65 / R 79.05 / F1 88.16; external Table Recall 81.86 on DocSAR-Patent-96 | Closest E2E prior; compare entity P/R/F1 and table recall, not just a single score |
| **HARVEST / H-Bench** ([preprint](https://doi.org/10.64898/2026.03.15.711910)) | Multi-agent extraction over USPTO; H-Bench | 164,877 patents, 3.15M records; ~80% agreement with BindingDB; $0.11/document | Industrial-scale comparator; H-Bench is a held-out benchmark if available |
| **PatCID** ([paper](https://www.nature.com/articles/s41467-024-50779-y)) | Patent pages → structures only; D2C-RND / D2C-UNI | 81M images, 14M structures; component precision/recall | Component comparator for structure detection/recognition; no activity link |
| **SureChEMBL** ([site](https://www.surechembl.org/)) | Patent compounds and locations | Large patent compound database | External coverage / sanity check; not document-level activity gold |
| **ChEMBL / BindingDB** | Curated bioactivity databases | Activity values and targets | External plausibility and coverage checks; not the primary gold |
| **MolParser / MolGallery / USPTO-5719** ([ICCV 2025](https://openaccess.thecvf.com/content/ICCV2025/html/Fang_MolParser_End-to-end_Visual_Recognition_of_Molecule_Structures_in_the_Wild_ICCV_2025_paper.html)) | Structure crops → SMILES | OCSR benchmark | Structure-component benchmark |
| **PubTables-1M / SciTSR** | Table images → structure | Table extraction benchmark | Optional table-discovery / cell component benchmark |
| **PatSnap sar-bench / PatentLSBench** ([card](https://huggingface.co/datasets/PatSnap/sar-bench)) | Patent SAR benchmark | Availability/licence must be checked | Potential external comparison; do not claim without access |

### Novelty positioning

MBForge should not claim “first SAR extraction from patents” — Doc2SAR, PatSAR
and HARVEST already exist. The defensible claims are:

- **document-grounded provenance**: every activity cell and structure carries
  page, bbox and evidence id;
- **explicit link basis**: `structure_evidence`, `name`, `smiles`, and
  `link_status` are recorded separately;
- **deterministic core workflow** with measurable component ablations, plus an
  optional agent enhancement evaluated separately;
- **two granularities**: fine annotation records and a coarse pair benchmark
  projected from them.

## 3. Evaluation object

The unit is a **document → claims** mapping, not a PDF file and not a free-text
answer.

### Fine-grained records (source of truth)

1. **Activity cell**
   - document id / SHA-256, page, table bbox/evidence id;
   - row/column indices, label raw/key, metric, raw value, operator, unit,
     qualitative bin/legend, assay target/system;
   - activity evidence ids.
2. **Structure link**
   - label key → structure;
   - structure evidence (page, bbox, evidence id), name (printed), SMILES /
     E-SMILES / InChIKey, identity level;
   - `basis`: `structure_evidence | name | smiles`;
   - `link_status`: `linked | ambiguous | structure_missing | not_tested`.
3. **Pair projection**
   - activity cell + label + structure link;
   - `pair_id`, `link_status`, `basis`, all source ids.

The coarse JSON must be generated from the fine records, never annotated
twice. A structure may be hundreds of pages away; `anchor.page` and
`subject.page` are independent.

### Output example

```json
{
  "doc_id": "fbd7a293",
  "activity": {
    "activity_id": "p51:t0:r5:c2",
    "label_key": "A-1",
    "metric": "IC50",
    "value": {"raw_text": ">100 (4%)", "operator": ">", "value": 100, "unit": "%"},
    "cell": {"page": 51, "table_idx": 0, "row_idx": 5, "col_idx": 2},
    "evidence_ids": ["cell-ev"]
  },
  "structure": {
    "page": 254,
    "bbox": [100, 200, 300, 400],
    "evidence_id": "structure-ev",
    "smiles": "...",
    "basis": ["structure_evidence"],
    "link_status": "linked"
  }
}
```

## 4. Dataset design

### Size target

The existing 13-document manifest is a development corpus. For a paper, target
at least:

- **50 held-out documents** from different families (100 if annotation capacity
  allows);
- **2,000 activity cells** and **1,500 linked pairs**;
- **300–500 structure crops** for the structure component;
- **20–30 no-SAR / negative pages** to measure false positives and table
  discovery.

Comparable published studies are larger: DocSAR-200 has 200 documents; PatSAR has
214 core patents and 8,226 SAR entities. A 30–40 document set is a pilot, not a
paper-scale held-out set unless it is combined with an external benchmark. The
pilot remains 2 documents × 10–15 pages and 60–100 pairs.

### Strata

| Stratum | Minimum |
|---|---|
| CN scanned, table + examples | 6 docs |
| US/WO scanned, multi-column tables | 6 docs |
| EP/JP/KR, native or machine translated | 4 docs |
| Granted B / application A / utility | 3 docs |
| Markush / salt / polymorph / reaction scheme | 3 docs |
| Cross-page structure (activity and structure separated) | 5 docs |
| No-SAR / negative pages | 20–30 pages |

### Splits and leakage

- Split by **document**, then by **patent family**; no family crosses splits.
- Deduplicate structures by InChIKey and scaffold (Bemis–Murcko) across splits.
- Hold out table templates and languages as separate strata.
- Freeze a **private held-out** set before the first reported run.
- Public patents may be in DeepSeek pretraining: add a temporal or private
  holdout and state the contamination risk.
- Never feed gold annotations, benchmark files or retrieval results into the
  model prompt.

## 5. Annotation protocol

- Page image is truth; OCR text is evidence, never silently corrected.
- Two independent annotators; third adjudicates; report Cohen's κ and
  disagreements.
- Annotate activity cells first, then the label mapping, then the structure
  link. This follows the reading order and prevents structure search from
  steering the activity reading.
- Record `page_annotation: exhaustive | targeted`.
- `absent` only on exhaustive pages; `insufficient_evidence` for unreadable
  or ambiguous cases.
- For structures record the identity level: exact stereo, exact isotopes,
  connectivity, parent after desalting, tautomer collapsed.
- Every present record has at least one activity evidence id and, for a linked
  pair, one structure evidence/name/SMILES proof.
- Corrections append a new version; never edit a frozen record.

## 6. Systems and ablations

MBForge is primarily an orchestrated model workflow. The agent is an optional
layer, so it must be switched off for the release result.

| ID | System | Agent | Purpose |
|---|---|---|---|
| S0 | DeepSeek + PI Agent, raw PDF | yes | out-of-box general agent |
| S1 | DeepSeek + PI Agent + same OCR/tools | yes | fair generic-agent baseline |
| S2 | DeepSeek + OCR → structured JSON (direct) | yes | simplest LLM baseline |
| S3 | **MBForge core** (no agent) | no | primary release result |
| S4 | **MBForge core + agent** | yes | optional enhancement result |
| A1 | MBForge core − table structure | no | table layout contribution |
| A2 | MBForge core − OCSR / MolParser | no | structure recognition contribution |
| A3 | MBForge core − deterministic linking | no | linking contribution |
| A4 | MBForge core + gold tables | no | isolate table errors |
| A5 | MBForge core + gold structures | no | isolate structure errors |
| A6 | MBForge core + gold links | no | isolate link errors |
| X1 | Another model + MBForge core | no | model/backbone sensitivity (optional) |

The main comparison is **S3 vs S1**, not S4 vs S1: a system that needs an
agent to reach baseline should not be reported as if the core workflow did it.
S4 answers a separate question: how much does the optional agent add on top of
the same core facts?

PI Agent must be sandboxed: no network, no access to `tests/gold`, no retrieval
of benchmark answers. Record model version, temperature, max steps, token
budget, retry policy and cost.

Comparison rules:

- Same PDF bytes, page DPI, OCR output and schema.
- Invalid JSON counts as failure; do not hand-repair outputs.
- Report token, latency and cost.
- Repeat stochastic systems at least 3 times; report mean and variance.
- MBForge deterministic runs should produce identical ids for unchanged inputs.

## 7. Metrics

### Primary E2E

- **Table recall / precision**: did the system find the activity tables?
- **Cell exact F1**: metric, raw value, operator, unit, row/column and label.
- **Label→activity F1**: correct cell-to-label association.
- **Structure resolution accuracy**, split by `basis`.
- **Link precision / recall / F1**, with false-link rate.
- **Triple F1**: `(label, measurement, structure)` all correct.
- **Coverage–risk curve**: precision as a function of abstention.
- **Structure-missing rate** and **ambiguous rate**.

### Component

- Table detection at IoU thresholds; row/column structure.
- OCSR: InChIKey exact, stereo/isotope identity, invalid SMILES rate.
- Activity normalization: unit, operator, censoring, qualitative legend.
- Linking: label mapping, cross-page resolution, name-based resolution.

### Agent enhancement metrics

- **Agent invocation rate**: share of documents/pairs where the agent is called.
- **Agent change rate**: share of core facts the agent edits.
- **Agent correction precision**: changed facts that become correct.
- **Agent harm rate**: correct core facts changed to wrong facts.
- **Delta vs core**: S4 − S3 on the same test set, overall and per stratum.
- **Cost per corrected fact** and latency; report agent tokens/steps.
- **Trigger quality**: does the gate select cases that actually need help?
- **Evidence preservation**: every agent correction still has page/bbox/evidence.

Do not evaluate the agent only on cases where it was invoked. Report S3 and S4
on the full test set, then break down by invocation/trigger stratum.

### Statistics

- Cluster bootstrap by document, sensitivity by family.
- Report 95% CIs; no single aggregate without per-stratum table.
- Report human ceiling and inter-annotator agreement.
- Report error taxonomy counts.

## 8. Release gates

Hard gates:

1. Every emitted fact has an evidence/page/bbox.
2. No fabricated values, labels or SMILES.
3. No committed pair with `link_status != linked`.
4. No family overlap between development and held-out.
5. Reproducible ids and deterministic core output; agent runs are repeated and
   reported as stochastic.
6. The core result is reported with the agent disabled.
7. Agent edits never remove evidence and never invent values.
8. Frozen gold version and manifest hash.
9. Predictions and config archived with the paper.

Quality targets are set after the pilot; do not invent thresholds before seeing
the baseline. Report at least table recall, cell F1, link precision and triple
F1 per stratum.

## 9. External validation

At least one of:

- **DocSAR-Patent-96** (public subset of Doc2SAR) — compare Table Recall and
  entity P/R/F1 under the same parsing rules.
- **H-Bench** (if released) — held-out structure/activity evaluation.
- **PatSAR** data (if available) — 214 PARP patents / 8,226 entities.
- **PatSnap SAR benchmark** (if licence permits).

If an external dataset cannot be redistributed or run, say so explicitly and
report a reproduced subset. Do not compare numbers from different model
versions as if they were a head-to-head run.

### Application-level validation for a drug-discovery audience

Benchmark accuracy alone is not enough for a chemistry audience. Add:

- **Database overlap**: for a target/patent subset, compare extracted pairs with
  ChEMBL/BindingDB. Report exact-structure plus activity matches, and separate
  database coverage from extraction errors; these databases are not complete
  gold.
- **Case study**: pick 2–3 targets and show the extracted SAR table, potency
  series, selectivity or assay context. Have a medicinal chemist review the
  output.
- **Curation-cost study**: measure time and error rate for a chemist curating a
  patent with and without MBForge; report the workflow, not only F1.
- **Downstream check**: use the extracted SAR to reproduce a known trend or
  prioritise a compound series; state clearly that this is illustrative, not
  prospective validation.

## 10. Paper artifacts

Minimum tables/figures:

1. Dataset statistics and strata.
2. Related-work functional comparison / benchmark comparison.
3. Main E2E results: core (S3), core+agent (S4), PI baselines; table recall,
   cell F1, link F1, triple F1, cost.
4. Agent enhancement: invocation/change/correction/harm rates and delta vs core.
5. Ablations: table / structure / linking / model.
5. Error taxonomy and qualitative examples.
6. Cross-page structure-linking example (activity page vs structure page).
7. Calibration/coverage–risk curve.
8. Reproducibility statement and data/code availability.

## 11. Timeline

| Stage | Work | Output |
|---|---|---|
| P0 | Freeze schema v2, annotator, adjudicator | done / pilot-ready |
| P1 | 2-doc pilot, κ and time per pair | pilot report |
| P2 | 50–100 held-out docs, 2,000+ cells | gold v1 |
| P3 | Baselines and MBForge ablations | main results |
| P4 | External benchmark run | external table |
| P5 | Error analysis and paper | submission |

## 12. Risks

- **Leakage**: public PDFs may be in model pretraining; use private/time holdout.
- **Annotation cost**: 1,000+ cells is expensive; pilot measures the real rate.
- **Structure ambiguity**: Markush, salts, stereo and tautomers; record identity
  level, do not force one SMILES.
- **Label collisions**: same label on multiple pages; scope by table/section.
- **PDF heterogeneity**: scanned vs native, rotated tables, machine translation.
- **Metric gaming**: coverage and false-link rate must accompany F1.
- **Related-work mismatch**: Doc2SAR/PatSAR/HARVEST differ in models, prompts and
  annotation units; report the comparison protocol, not just numbers.
