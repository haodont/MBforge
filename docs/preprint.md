# MBForge: A Local-First, Evidence-Grounded System for Structure–Activity Extraction from Molecular Patents

**Preprint draft — 3 December 2026**

**Authors:** [to be completed]  
**Affiliations:** [to be completed]  
**Correspondence:** [to be completed]

> **System report.** This version describes the MBForge system and its
> evaluation protocol. It does not report held-out benchmark numbers yet; the
> protocol in §8 is fixed before the first held-out run so that the core result,
> the optional-agent result and the baselines are not conflated after the fact.

## Abstract

Molecular structures and their bioactivities are among the most valuable
machine-readable data in chemistry, yet much of this information remains locked
in patents and scientific papers as heterogeneous page layouts, multi-page
tables, structure drawings and assay prose. Recent multimodal systems have shown
that end-to-end extraction is feasible, but they often provide only coarse page
citations, entangle table recognition, structure recognition and linking in a
single model, and make it difficult to separate a deterministic extraction
result from optional agent assistance.

We present **MBForge**, a local-first system for extracting document-grounded
structure–activity records from molecular-science PDFs. MBForge first persists
layout regions, text spans, table cells and molecule crops as source evidence
with page and bounding-box provenance. Activity readings and structure links are
stored as separate first-class records, and structure–activity pairs are
projected from those records rather than annotated a second time. A
deterministic core performs local layout analysis, OCR, table-structure
recovery, molecule detection, E-SMILES recognition and document-local label
resolution and association. The Patent stage is deterministic and re-derivable;
no chat model is required for the core result. An optional agent layer reads the
same evidence through a capability API and can propose corrections, but its
supported mutation path is capability-gated and every review correction remains
a human decision.

MBForge is not proposed as the first SAR extraction system. Its contributions
are an explicit evidence contract, a componentized deterministic core, a
document catalog and review workflow that expose uncertainty, and a separate
evaluation of optional agent enhancement. We describe the system architecture,
its data contract and its failure boundaries, and specify a pre-registered
evaluation against public patent-SAR benchmarks and a held-out curated corpus.
The system is intended for evidence review and database construction, not
unattended regulatory curation.

**Keywords:** patent mining, structure–activity relationships, document
understanding, optical chemical structure recognition, provenance,
human-in-the-loop, agents

## 1 Introduction

Structure–activity relationships (SARs) are central to medicinal chemistry,
materials discovery and computational drug design. Patents are the largest
public source of these relationships, but the facts are not printed in a
single machine-readable table. A patent may spread a compound's structure,
synthesis, assay description and potency value across dozens or hundreds of
pages; a table may continue onto the next page; a structure may be referenced by
a number rather than a name; and a Markush claim may describe a family rather
than a single compound. Extracting a usable SAR record therefore requires more
than converting a PDF page into text. It requires recovering the document's
claims together with the evidence that supports each claim.

Recent work has made substantial progress. Doc2SAR and the DocSAR-200 benchmark
formulate document-level SAR extraction and combine multimodal models with
domain tools [1]. PatSAR evaluates a prompt-based workflow on a PARP patent
corpus [2]. HARVEST applies a multi-agent pipeline at industrial scale [3].
PatCID demonstrates large-scale extraction of chemical structures from patent
pages [4]. MolParser and MinerU.Chem advance optical chemical structure
recognition (OCSR) and document-level chemistry parsing [5, 6]. These systems
establish that the individual perception problems are tractable.

Three problems remain for scientific use. First, **provenance is often
coarse**. A generated row may cite a page, but not the table cell, the structure
crop or the printed label that justified the link. A curator then cannot
distinguish a reading error from a linking error, and a database cannot audit a
claim after the model changes.

Second, **the extraction path is often monolithic**. When one model finds the
table, reads the value, recognizes the structure and decides the link, the
errors compound. A system can improve on an aggregate benchmark while a
component regresses, and an ablation cannot say whether the gain came from
layout, chemistry or language reasoning.

Third, **optional reasoning is conflated with the core result**. An agent can be
useful for damaged headers, cross-page references and repair. If the agent is
always on, however, a benchmark score does not reveal whether the deterministic
pipeline works, whether the agent is performing the chemistry, or whether the
system is reproducible. For an evidence-oriented workflow, these are distinct
claims.

MBForge addresses these problems with four design decisions. It persists
evidence before deriving facts; it keeps the extraction core deterministic and
componentized; it derives fine-grained records and coarse pairs from one source
of truth; and it treats the agent as an optional, gated layer evaluated on top
of a fixed core.

### 1.1 Contributions

The main contributions of this report are:

1. **An evidence-first data contract.** Documents, source evidence, activity
   measurements, structure records and attribution links are separate objects.
   Each emitted fact refers to page-level evidence, and each link records its
   identity basis and status.
2. **A deterministic extraction core.** Local layout, OCR, table reconstruction,
   molecule detection, E-SMILES recognition and document-local association are
   combined without a chat model. The core exposes table, structure and linking
   components for ablation.
3. **A document catalog and review surface.** Examples, preparations, assays,
   tables, figures and formulas are exposed as navigable groups whose leaves
   retain evidence handles. Low-confidence cells and unresolved links become
   review items rather than silent guesses.
4. **A separate evaluation of optional agent enhancement.** The core is measured
   with the agent disabled; the agent is evaluated on the full test set,
   including correction, harm and cost, not only on the cases it chose to edit.

## 2 Related Work

### 2.1 SAR extraction from scientific documents

Doc2SAR introduces DocSAR-200, a 200-document benchmark spanning patents and
literature, and combines a multimodal model with OCSR and post-processing tools
[1]. Its evaluation emphasizes table recall and the complete recovery of
structure–activity rows. PatSAR applies a prompted language-model workflow to
patent SAR tables and evaluates entity-level precision, recall and F1 on a PARP
patent corpus [2]. HARVEST approaches extraction at industrial scale with a
multi-agent pipeline and the H-Bench evaluation set [3].

These systems establish the task and its evaluation vocabulary. MBForge differs
in its emphasis on document-grounded evidence and on separating the
deterministic core from the optional agent. It also reports fine-grained
measurements and links rather than only a projected pair table.

### 2.2 Table understanding and document parsing

Table extraction has an established benchmark tradition, including
PubTables-1M [7] and SciTSR [8] for table structure and cell recovery. Patent
tables add a chemical complication: a cell can contain a drawing rather than
text. MBForge
therefore masks molecule regions before table OCR, represents them as `[MOL:n]`
tokens in the owning cell, and resolves those tokens through the molecule pass.
This is closer to a chemistry-aware document parser than to a generic table
extractor.

### 2.3 Optical chemical structure recognition

MolParser formulates OCSR as end-to-end image-to-sequence recognition and
introduces E-SMILES, which extends SMILES with tokens for attachment points,
abstract rings, repeating units and Markush fragments [5]. PatCID demonstrates
large-scale structure extraction from patent pages [4]. MinerU.Chem adds a
chemistry layer to the MinerU document parser with modules for chemistry
relevance filtering, molecule detection, identifier extraction, structure
recognition and reaction parsing [6].

MBForge uses MolDetv2-FT to detect structure regions and MolParser-Mobile-V2 to
read each crop into SMILES/E-SMILES. RDKit validates the resulting chemistry.
These components are evaluated separately from activity extraction and linking,
because a correct structure and a correct activity value do not imply a correct
pair. Unlike structure-only systems, MBForge treats the pairing as a first-class
output with an explicit link basis.

### 2.4 Agentic extraction and provenance

General agents can plan, call tools and repair failures, and recent work applies
them to scientific document workflows. The flexibility that makes an agent
useful also makes the extraction path harder to reproduce and audit. MBForge's
agent is deliberately outside the core. It receives capability tools for reading
evidence, searching documents, inspecting pages and filing review proposals; it
does not receive a dedicated database-write capability. The core remains
deterministic, and the agent's effect is measured as a delta on a fixed core.

Provenance has been a recurring requirement in scientific databases, but it is
often reduced to a page citation. MBForge records evidence at region and cell
level and keeps the link basis (`structure_evidence`, `name` or `smiles`) beside
the link. This allows a curator to ask not only whether a pair is correct, but
what kind of proof produced it.

### 2.5 Positioning

MBForge does not claim to be the first SAR extraction system. Doc2SAR, PatSAR,
HARVEST and PatCID already occupy that space, and MinerU.Chem covers
document-level chemistry parsing. The defensible claims are narrower:

- document-grounded provenance for values, structures and links;
- an explicit link contract with separate identity bases and statuses;
- a deterministic core with component ablations;
- a separately measured optional agent;
- two granularities projected from one evidence source.

## 3 System Overview

MBForge is a local-first application. A FastAPI backend owns the pipeline, the
SQLite database, the model runtime and the agent session; a React workbench
renders documents, PDF pages, evidence boxes, the molecule library, the review
queue and the processing queue. The workbench is a display surface rather than
an operation surface: imports, reprocessing, corrections, bindings and review
decisions are capability calls, so every write has one gate and one audit path.

The active pipeline is:

![Figure 1](figures/mbforge-pipeline.png)

*Figure 1. The active MBForge pipeline. Extract is the single producer of
canonical source evidence; Markdown and Patent consume that evidence. SQL is the
only evidence store. The optional agent reads through the capability API and is
not part of the deterministic core.*

**Table 1. Pipeline modules (draft).**

| Module | Function |
|---|---|
| Extract — layout/text/table | Renders pages, detects typed regions, reads text and table cells, and records page-local evidence |
| Extract — molecule pass | Detects structure regions and recognizes SMILES/E-SMILES from crops |
| Markdown | Assembles a readable document from evidence; stitches cross-page table continuations only in the view |
| Patent | Deterministically resolves labels and associates readings with structures; publishes facts |
| Catalog | Projects committed facts and evidence into a navigable document tree |
| Agent (optional) | Reads evidence through capabilities and proposes review actions |

A document is imported once and processed as one queue job. The job runs the
`extract → markdown → patent` suffix for that document generation. A failure is
visible as a failed job rather than a partially published document; a re-run
replaces the document's derived state. The queue is durable, and the worker owns
one document generation at a time, so two stages cannot race on the same
document.

The core is local. Page rendering, layout detection, page text and table OCR,
molecule detection and structure recognition all run against local model files.
No cloud OCR service is called. The optional agent may use a remote
OpenAI-compatible chat model, but that model is outside the deterministic core
and is disabled for the release evaluation.

## 4 Evidence Model

### 4.1 Identities

A document is identified by the first eight hexadecimal characters of the
SHA-256 digest of its bytes. Identical bytes resolve to one document; the stored
file name must be unique within the library. The short identifier is both the
storage key and the human/agent handle. Evidence, measurement and link records
carry their own identities so that a downstream artifact can refer to a source
without copying it.

The evidence identity is the citation handle used throughout the system. A
document catalog leaf, a review item, a measurement row and an exported pair all
point back to evidence rather than to a free-text quotation. This is the
mechanical basis of the “no unsupported fact” rule.

### 4.2 Objects

**Table 2. Core objects in the evidence model (draft).**

| Object | Role | Representative fields |
|---|---|---|
| Document | One imported PDF and its lifecycle | `doc_id`, file name, language, text-layer flag, status |
| Source evidence | A persisted page region, text span, table cell or molecule crop | `evidence_id`, page, bbox, kind, text/JSON payload |
| Measurement | One activity reading, with or without a structure | metric, raw value, operator, unit, assay context, evidence ids |
| Structure record | A recognized or curated chemical structure | SMILES/E-SMILES, source crop, identity level, evidence id |
| Attribution | A link from a measurement to a structure | measurement id, structure id, basis, status, evidence ids |
| Review item | An explicit uncertainty or human decision | kind, target, page/bbox, payload, status |
| Facts artifact | A published, rebuildable projection | document facts, committed revision, derived catalog |

The fine-grained records are the source of truth. A **measurement** is stored even
when no structure can be attached; an unattributed reading is data, not a
silently dropped row. A **structure link** records how identity was established:
from the printed structure evidence itself, from a printed name, or from a
SMILES/name resolution path. A link also carries a status such as `linked`,
`ambiguous`, `structure_missing` or `not_tested`.

The coarse pair table is generated from measurements plus links. It is never
annotated independently. This prevents the common failure mode in which a
document-level pair file and a cell-level annotation disagree because they were
curated twice.

### 4.3 Evidence invariants

The implementation enforces five invariants:

1. Every emitted fact has an evidence/page/bbox reference.
2. A value is not invented to repair an unreadable cell; unreadable evidence
   becomes an explicit review or abstention.
3. A structure must come from a detector/parser result, a printed structure, or a
   recorded human correction; it is not hallucinated from a compound name.
4. A pair is published only when its link status is `linked`; ambiguous and
   missing links remain visible as excluded or unresolved records.
5. A human or agent correction is appended as a decision with a target and
   evidence; it does not erase the pre-correction record.

These invariants are stronger than “the row looks plausible”. They make the
system useful for curation even when recall is imperfect, because the curator
can see what was read, what was linked and what was refused.

### 4.4 Storage and projections

SQLite is the only evidence store. The database holds documents, source evidence,
measurements, attribution, molecules, review state and committed facts. Document
artifacts under `storage/{doc_id}/` are rebuildable projections or source files:
the imported PDF, Markdown, crops, a facts JSON and a cached document catalog.
There is no second evidence branch that can drift from SQL.

The document catalog is a derived read surface. It groups the document into
examples, preparations and assays, and keeps table, figure and formula groups
with their printed captions. Its leaves carry one evidence identity. The cache is
reused only while its document, version and committed Patent revision match, so a
changed fact set invalidates the navigation view rather than serving stale
structure.

## 5 Extraction Modules

### 5.1 Layout, text and tables

The Extract stage renders each page and runs a local layout model to obtain typed
regions: text, tables, figures, headers, footers and molecule-like areas. Reading
order is computed from those regions rather than from raw OCR line order, which
matters for multi-column patent pages. Region text is read locally with RapidOCR [13]; OCR line
boxes are used for ordering and attribution, while persisted text evidence uses
the layout region as its spatial authority.

Tables are the hardest layout object. MBForge supports two complementary paths:

- **Ruled tables.** Drawn horizontal and vertical rules become a cell grid, and
  each cell is read independently.
- **Borderless tables.** Printed rows are reconstructed from OCR line geometry and
  column alignment.

Both paths mask molecule cells before OCR and write `[MOL:n]` tokens into the
owning cell. A cell read below a confidence threshold becomes a review item, with
its row, column, text and confidence preserved. A table that continues on the
next page is stitched only in the Markdown view: the first fragment supplies the
header, later fragments add data rows, and every fragment's evidence identity is
retained. The SQL evidence remains page-local and is never merged.

Caption handling is deterministic. The catalog attaches a table caption printed
immediately before the table, even when page furniture or a page boundary sits
between them. A cross-page caption is accepted only when the geometric and
content conditions support it (the table is the first content on its page and the
previous page's last content is the caption); the catalog does not guess a
caption printed after the table. It also rejects prose such as “Table 1 lists …”
that merely mentions a table. Figure captions are assigned by containment or by a
bounded geometric relationship; unmatched labels are left unmatched rather than
attached to the nearest object without geometric support.

### 5.2 Molecule detection and structure recognition

A separate render drives the molecule pass. MolDetv2-FT detects structure
bounding boxes; MolParser-Mobile-V2 reads each crop into a layer-1 SMILES and a
layer-2 E-SMILES representation. E-SMILES preserves attachment points (`<d>`) and
ring-level regio-uncertain groups (`<r>`), which is important for Markush and
patent drawings that are not ordinary small molecules. RDKit [12] validates the
resulting chemistry; an invalid string becomes an explicit recognition failure,
not a fabricated structure.

Molecule labels are read from crop offcuts by local OCR. The label resolver has a
defined hierarchy: repeated printed labels on the page, then page text, then the
document's caption lexicon. The document spelling census is computed once and
reused, so a spelling variant does not silently become a new compound. When the
label cannot be resolved, the structure is still stored; it is simply not linked
to an activity reading.

### 5.3 The Patent stage

The Patent stage is deterministic and single-pass. It reads the document's SQL
evidence, identifies examples, preparations and assay sections, groups tables,
figures and formulas, resolves printed designations and associates activity
readings with structures. It publishes one facts artifact and re-persists only
the molecules it can link to a reading. No language-model call exists in this
stage.

The stage is document-local on purpose. A structure may be hundreds of pages
away from its assay, but the association is still established from the document's
own printed evidence, not from an external database or a model's prior knowledge.
When the evidence is insufficient, the result is an explicit link status such as
`structure_missing`, `ambiguous` or `not_tested`.

The current implementation declares some behaviours unsupported rather than
guessing. The clearest example is a caption that names a stereoisomer family:
one caption may cover four drawings and say “1-P1 or 1-P2 or 1-P3 or 1-P4”. The
structures are recognized, but the system refuses to choose one member of the set
as the compound. The reading is reported as unattributed with a dedicated reason.
This is a deliberate precision-over-recall decision, and it is part of the
system's scientific contract.

### 5.4 Document catalog

A flat list of evidence is not a usable reading surface for a 300-page patent.
The document catalog builds a navigable tree from the committed facts and
evidence: one node per example, preparation or assay, and table/figure/formula
groups that keep their printed caption. Expanding a node returns its leaves; a
leaf carries the evidence identity that a reviewer can open on the PDF page.

The catalog is a projection, not a second database. It is rebuilt when the
committed facts revision changes, and it never invents a relation that the facts
do not contain.

## 6 Optional Agent Layer

MBForge's agent exists because some documents contain exactly the cases a
deterministic pipeline should flag but not guess: a table whose header is damaged,
a designation whose caption is a set, a structure that is printed far from its
assay, or a label that appears in two incompatible forms. The agent can inspect
the same evidence, search across the document, render a page region, re-run
molecule recognition on a crop, and propose a review decision.

The agent is not a second extraction pipeline. It is bounded by the capability
API:

- read-only capability calls need no credential;
- mutating calls require a per-library capability token;
- the agent has no dedicated database-write capability;
- `propose_review` files a proposal but does not apply it;
- a human decision is the only path that commits a review correction.

The runtime is PydanticAI [14] with one OpenAI-compatible chat model configured from
the library settings. The agent receives the capability manifest, local
repository tools and state tools; sessions, event logs and memory are persisted
under the library's `agent/` directory. This gives the workbench a conversational
surface without making the core result depend on a remote model.

The scientific value of the agent is expected to be concentrated in **residual
uncertainty**, not in routine extraction. That expectation is a hypothesis to be
tested, not a result. Section 8 therefore evaluates the agent on the full test
set, with invocation, change, correction, harm and cost measured separately.

## 7 Workbench and Reproducibility

The React workbench presents the document library, the PDF page with evidence
bounding boxes, the molecule library, the review queue and the processing queue.
The review center records the reviewer's confirm/reject directly through
`POST /api/v1/review/decide`; the conversation path remains for items that need
more context: the agent surfaces a review item with a stable reference, the
person answers, and only that answer triggers `decide_review`. Both paths run
the same per-kind handler, so a confirmed correction still writes the SMILES
and a confirmed proposal still applies its payload.

The runtime is local-first:

- the default library root is a folder next to the source tree;
- settings, logs, model weights and the SQLite database live under that root;
- model weights resolve through one cache and are loaded once per process;
- a queue job runs one document generation, so extraction has a single writer;
- the core pipeline makes no cloud OCR call.

The capability token is stored under the library root and is the only write gate
for mutating calls. The HTTP surface is reads plus the capability endpoint; there
is no general-purpose `PUT`/`PATCH`/`DELETE` API for documents or facts. This
keeps the agent's authority explicit and auditable.

## 8 Evaluation Protocol

### 8.1 Claims and release rule

The evaluation tests five claims separately:

1. **Core end-to-end extraction.** MBForge core, with the agent disabled, finds
   activity tables, reads cells, resolves identities and links structures from a
   patent PDF.
2. **Agent enhancement.** On the same core facts and with the same tools, the
   optional agent improves a defined subset at measurable cost and with
   measurable harm.
3. **Workflow advantage.** MBForge core and core+agent are compared with a generic
   agent and a direct OCR+LLM baseline under the same PDF, OCR and tool budget.
4. **Component attribution.** Core ablations and oracle components show whether
   table structure, structure recognition or deterministic linking drives the
   result.
5. **Generalisation and practicality.** Results hold across jurisdictions,
   languages, scanned/native PDFs and patent families, at acceptable cost,
   latency, determinism and evidence coverage.

The release claim is claim 1. Agent gains are reported as a delta on top of the
core, never as a substitute for a weak core. Because the held-out set is not yet
frozen, this report makes no accuracy claim.

### 8.2 Evaluation object and gold standard

The unit is a **document → claims** mapping. Fine-grained records contain the
activity cell, the structure link and their evidence; the coarse pair file is
projected from them. A pair is not a separate annotation.

Annotation follows a fixed order: activity cells first, then the label mapping,
then the structure link. The page image is truth; OCR text is evidence and is
never silently corrected. Two annotators work independently, a third adjudicates,
and inter-annotator agreement is reported. Each correction appends a new version;
a frozen record is never edited in place.

Every present record has at least one activity evidence identity and, for a
linked pair, a structure evidence, name or SMILES proof. An `absent` judgment is
allowed only on an exhaustively annotated page; otherwise the record is
`insufficient_evidence`.

### 8.3 Data design

The development corpus is not the paper's held-out set. The target is:

- 50–100 held-out documents from different families;
- approximately 2,000 activity cells and 1,500 linked pairs;
- 300–500 structure crops for the structure component;
- 20–30 no-SAR or negative pages for false-positive measurement.

The strata include Chinese scanned patents, US/WO scanned multi-column tables,
EP/JP/KR native or translated documents, granted and application documents,
Markush/salt/polymorph/reaction-scheme pages, and documents whose activity and
structure are separated by many pages. Splits are by document and then by patent
family; no family crosses the split. Structures are deduplicated by InChIKey and
scaffold across splits. Public patents may be present in model pretraining, so a
temporal or private holdout and an explicit contamination statement are required.

### 8.4 Systems and ablations

**Table 3. Planned systems and ablations (no measurements yet).**

| ID | System | Agent | Purpose |
|---|---|---|---|
| S0 | General agent, raw PDF | yes | out-of-box baseline |
| S1 | General agent with the same OCR/tools | yes | fair agent baseline |
| S2 | OCR → structured JSON, direct LLM | yes | simplest LLM baseline |
| S3 | **MBForge core** | no | **primary release result** |
| S4 | MBForge core + agent | yes | optional enhancement |
| A1 | MBForge core − table structure | no | table contribution |
| A2 | MBForge core − structure recognition | no | OCSR contribution |
| A3 | MBForge core − deterministic linking | no | linking contribution |
| A4 | MBForge core + gold tables | no | isolate table error |
| A5 | MBForge core + gold structures | no | isolate structure error |
| A6 | MBForge core + gold links | no | isolate link error |

The primary comparison is **S3 vs S1**, not S4 vs S1. A system that needs an agent
to reach baseline should not be reported as if the deterministic workflow did it.
S4 answers a different question: how much does the optional agent add on top of
the same core facts?

All systems receive the same PDF bytes, page rendering, OCR output and output
schema. Invalid JSON counts as a failure and is not hand-repaired. Stochastic
systems are repeated at least three times and reported with mean and variance;
the deterministic core must produce identical identities for unchanged inputs.
The agent is sandboxed: no network, no access to gold files and no retrieval of
benchmark answers.

### 8.5 Metrics

Primary end-to-end metrics:

- table recall and precision (did the system find the activity tables?);
- cell exact F1 (metric, raw value, operator, unit, row/column and label);
- label-to-activity F1;
- structure-resolution accuracy, split by link basis;
- link precision, recall and F1, with false-link rate;
- triple F1 for `(label, measurement, structure)`;
- coverage–risk and abstention curves;
- structure-missing and ambiguous rates.

Component metrics cover table detection at IoU thresholds, row/column structure,
OCSR identity (InChIKey, stereo/isotope level, invalid-SMILES rate), activity
normalisation (unit, operator, censoring, qualitative legend) and label mapping.

Agent metrics are reported on the full test set, not only on invoked cases:

- agent invocation rate;
- agent change rate;
- correction precision (changed facts that become correct);
- harm rate (correct core facts changed to wrong facts);
- S4 − S3 delta overall and per stratum;
- cost per corrected fact, token use, steps and latency;
- trigger quality (does the gate select cases that need help?);
- evidence preservation after every agent edit.

Statistics use cluster bootstrap by document, sensitivity by family and 95%
confidence intervals. Results are reported per stratum; no single aggregate is
reported without the stratum table. The human ceiling and inter-annotator
agreement are reported alongside the system results.

### 8.6 External validation

At least one external benchmark is required: DocSAR-Patent-96 from Doc2SAR [1],
H-Bench from HARVEST [3] if available under a usable licence, PatSAR data [2], or
the PatSnap SAR benchmark if its licence permits. Comparisons use the same parsing
rules and the same model versions; reported numbers from different model versions
are not treated as a head-to-head result. If a dataset cannot be redistributed or
run, the paper says so and reports a reproduced subset.

Benchmark accuracy alone is not sufficient for a drug-discovery audience. The
evaluation also includes:

- **database overlap**: exact-structure and activity matches against
  ChEMBL [10]/BindingDB [11], with database coverage separated from extraction
  error; large patent structure collections such as SureChEMBL [9] are used as
  an external coverage check, not as document-level activity gold;
- **case study**: two or three targets with an extracted SAR series and assay
  context, reviewed by a medicinal chemist;
- **curation cost**: time and error rate for a chemist curating a patent with and
  without MBForge;
- **downstream check**: reproduce a known trend from the extracted SAR, clearly
  labelled illustrative rather than prospective validation.

### 8.7 Release gates

A result is not released unless:

1. every emitted fact has evidence, page and bbox;
2. no fabricated value, label or SMILES is present;
3. no committed pair has a link status other than `linked`;
4. no patent family crosses development and held-out splits;
5. the core output is reported with the agent disabled;
6. the core is deterministic for unchanged inputs;
7. agent edits preserve evidence and never invent values;
8. gold version and manifest hash are frozen;
9. predictions and configuration are archived with the paper.

Quality targets are set after the pilot. We do not invent thresholds before
seeing the baseline; the paper reports the full stratum table and the error
taxonomy.

## 9 Discussion and Limitations

MBForge is intentionally conservative, and its current boundaries are part of the
contribution.

**Set-valued designations.** A caption that names several stereoisomers is not
resolved to one member. The structures are recognized, but the reading remains
unattributed with a dedicated reason. Supporting this needs a set-valued
designation type and a product decision about how an activity attached to a set
is stored.

**Cross-section structure references.** The system supports document-local
evidence and distance-aware association, but a structure that is only implied by
a name, a reaction scheme or an external claim may remain unlinked. A
name-to-structure step must be evaluated separately; it is not allowed to invent
a structure from a plausible name.

**Markush and salts.** E-SMILES preserves attachment and ring-level uncertainty,
but Markush enumeration, salt/parent normalization and polymorph identity are
separate chemical problems. The current system records identity level rather than
claiming a single canonical structure for every drawing.

**OCR and table structure.** Scanned patents contain small fonts, broken rules,
multi-column layouts and damaged headers. Cell-level confidence and review items
make failures visible, but they do not eliminate them. Tables with a legend-named
endpoint, transposed tables or inline structure columns remain difficult.

**Coverage is not omniscience.** The system abstains. An unattributed reading or
a missing structure is an explicit outcome, not a promise that the document has
no such fact. Users must read coverage and abstention alongside precision.

**Evaluation scope.** This report has no measured results. The protocol is
designed to prevent a confound common in agentic extraction: a strong agent score
on a weak core. Until the held-out run is complete, performance claims remain
hypotheses.

**Contamination and licensing.** Public patents may be in language-model
pretraining data, and model weights carry their own licences (some MolDet weights
are non-commercial). The paper will state the model versions, licences, holdout
strategy and contamination risk rather than treating benchmark scores as clean
generalization evidence.

## 10 Conclusion

MBForge treats patent SAR extraction as a document-grounding problem rather than a
text-generation problem. Its core is deterministic, local and evidence-first; its
optional agent is bounded, auditable and evaluated separately. The system is
designed to make three questions answerable at the level of a specific fact: what
was printed, which structure does it refer to, and what evidence supports the
link?

The next step is not another model. It is a frozen gold standard, a held-out
corpus and a pre-registered comparison of core, core+agent and generic-agent
baselines. This report records the system and that protocol before the numbers
exist, so the eventual claims can be read against the design that produced them.

## 11 Availability, Ethics and Broader Impact

MBForge is distributed as a local-first source workbench. The release artifact
will include the pipeline, the capability manifest, the schema and the evaluation
configuration; benchmark annotations and predictions will be released only where
the source-document and model licences permit redistribution.

The system processes public patent documents. It does not require patient data,
and it makes no clinical or regulatory claim. Extracted facts are research
records, not curated regulatory submissions. The workbench keeps a human decision
in the loop for corrections, and the evaluation reports abstention and coverage
rather than treating every unread fact as a negative.

Model and software licences are reported with the artifact. Some upstream
structure-detection weights are non-commercial, so the paper distinguishes the
open workbench code from any third-party weights a user must obtain separately.
The main broader-impact risk is over-trust in extracted SAR tables; the evidence
contract, review queue and coverage reporting are designed to counter that risk.

## References

1. Zhuang, J.; Li, K.; Hou, J.; Xu, M.; Gao, Z.; Cai, H. Doc2SAR: A Synergistic
   Framework for High-Fidelity Extraction of Structure–Activity Relationships
   from Scientific Documents. arXiv:2506.21625, 2025.
   <https://arxiv.org/abs/2506.21625>
2. PatSAR: patent structure–activity relationship extraction. *BMC
   Bioinformatics* (2026). <https://doi.org/10.1186/s12859-026-06587-w>
3. HARVEST / H-Bench: multi-agent extraction of structure–activity data from
   patents. Preprint (2026). <https://doi.org/10.64898/2026.03.15.711910>
4. Morin, L.; Weber, V.; Meijer, G. I.; Yu, F.; Staar, P. W. J. PatCID: An
   open-access dataset of chemical structures in patent documents. *Nature
   Communications* 15, 6532 (2024).
   <https://www.nature.com/articles/s41467-024-50779-y>
5. Fang, X.; Wang, J.; Cai, X.; Chen, S.; Yang, S.; Tao, H.; Wang, N.; Yao, L.;
   Zhang, L.; Ke, G. MolParser: End-to-end Visual Recognition of Molecule
   Structures in the Wild. *ICCV* (2025). arXiv:2411.11098.
   <https://arxiv.org/abs/2411.11098>
6. Yang, H.; Wu, J.; Wang, J.; et al. MinerU.Chem: A High-Precision System for
   Optical Chemical Structure and Reaction Recognition. arXiv:2608.03525, 2026.
   <https://arxiv.org/abs/2608.03525>
7. Smock, B.; Pesala, R.; Abraham, R. PubTables-1M: Towards Comprehensive Table
   Extraction from Unstructured Documents. arXiv:2110.00061, 2021.
   <https://arxiv.org/abs/2110.00061>
8. Chi, Z.; Huang, H.; Xu, H.-D.; Yu, H.; Yin, W.; Mao, X.-L. Complicated Table
   Structure Recognition (SciTSR). arXiv:1908.04729, 2019.
   <https://arxiv.org/abs/1908.04729>
9. SureChEMBL. <https://www.surechembl.org/>
10. ChEMBL. <https://www.ebi.ac.uk/chembl/>
11. BindingDB. <https://www.bindingdb.org/>
12. RDKit: Open-source cheminformatics. <https://www.rdkit.org/>
13. RapidOCR. <https://github.com/RapidAI/RapidOCR>
14. PydanticAI. <https://ai.pydantic.dev/>

*Bibliographic details for the model backends (MolDetv2-FT, MolParser-Mobile-V2,
Hiro-Layout) and the final author list will be completed before submission.*
