# Activity ↔ molecule association

Why this document: activity data (活性数据) frequently ends up attached to no
molecule. This records *how* an activity gets associated with a molecule and
*every* code path that leaves it unassociated, with the real inputs the parsers
see and the outcomes the current code actually produces.

The Patent stage is a **single deterministic pass with no language-model
(LLM, large language model) call in the backend**. It publishes what the rules
derive and reports what they cannot. Human or model-assisted review happens
later, out of band, through explicit capabilities (`assign_attribution`,
`propose_review`, `decide_review`); nothing in this document describes an
in-pipeline model step.

All observed results below were produced by running the real functions.

## 1. The association chain

- `PatentStage` mints `ActivityMeasurement` dicts from SQL (Structured Query
  Language) `source_evidence` (`stages/patent_stage.py::_extract`), then calls
  `associate_facts(...)` once.
- `associate_facts` (`patent/association.py`) sets `compound_entry_id`,
  `assay_method_id` and `linking_status`, and **may set `mol_id` directly**
  (`association.py:879,921`) when a reading already resolves to a structure
  without an entry path. It does not leave the structure link implicit.
- The molecule link therefore has two routes:
  1. `measurement → compound_entry_id → entry.entity_id (canonical SMILES,
     simplified molecular-input line-entry system) → molecules.activity`;
  2. `measurement.mol_id → candidate → molecules.activity` when no entry
     exists.
  The last hop is `publish_document_facts` → `_derived_rows`
  (`use_cases/documents/patent_facts.py:494-566`), which maps the resolved
  reference to a candidate through **both** identity spaces (`mol_id` and
  canonical SMILES, `:502-515`) and then updates `molecules.activity`.
- A reading whose designation no section declares is not left ownerless: the
  rule pass declares the printed designation itself (`association._declare_entry`,
  `:238-272`) with `review_status="pending"`, keyed in the space the print names
  — `化合物23` → `23`, `实施例23` → `@example:23`. The entry pass then resolves
  its structure exactly as for a section-declared entry, and
  `molecule_label_unresolved` reports the designations no candidate carries.
- Relation reports (`RELATION_ISSUE_CODES`) are recomputed on every
  association pass rather than appended to: `_clear_relation_issues`
  (`association.py:56-66`) removes stale reports, and the pass then emits only
  the relations it currently finds. There is no second pass and no
  model-supplied link to absorb.
- **Every reading is persisted to the SQL `measurements` table**, with or
  without a structure owner (`patent_facts.py:464-491`). The artifact
  `storage/{doc_id}/patent_facts.json` keeps the full `measurements[]` too, so
  an unlinked reading has two surfaces, not one.

Two labels are in play:

- `compound_entry_id` — a document-local compound declaration (a "化合物N"
  entry). An entry comes from the section title (`extract_entries_from_title`),
  from a designation the section **body** mentions (`extract_entries_from_body`),
  from an example section's own identity, or from the printed designation's
  self-declaration (`_declare_entry`, review pending).
- `mol_id` — the structure the reading resolved to, in the identity the
  persistence reads (a candidate's canonical SMILES). The rules may set it
  directly (`:879,921`); an accepted out-of-band attribution may also write it
  through the review capabilities.

`linking_status` lives on the measurement and is `linked` / `failed` / `pending`
(`domain/activity.py`). It is `failed` when **any** of the seven
`RELATION_ISSUE_CODES` (`association.py:43-53`) is attached to that measurement's
`fact_id` (`:649-656`):

```
compound_reference_unresolved, compound_entry_ambiguous,
assay_method_unresolved, molecule_label_unresolved,
molecule_candidate_ambiguous, molecule_candidate_rejected,
molecule_evidence_unresolved
```

Entry-level `molecule_*` issues are attached with `related_fact_id = entry_id`,
not the measurement id, so they do **not** downgrade the measurement. A reading
whose compound is bound but whose assay is unknown still reports `failed`; a
reading with no structure at all can still report `linked`. It is a relation
status, not a molecule indicator — read `measurement.mol_id` and
`entry.entity_id` for that question. (`molecule_candidate_rejected` is in the
set but is currently never emitted; `dangling_fact_reference` no longer exists
in code.)

## 2. Where an unassociated activity can end up

| Surface | Can hold an unassociated activity? | Evidence |
|---|---|---|
| `patent_facts.json` `measurements[]` | **Yes** — the full artifact keeps every reading, linked or not | `patent/artifact.py:61-64` |
| `measurements` (SQL) | **Yes** — no structural requirement; every reading is stored | `patent_facts.py:464-491` |
| `molecules.activity` (SQL) | No — needs a persistable candidate and a named owner | `patent_facts.py:494-566` |
| `measurement_attribution` (SQL) | Optional `reading → structure` links, zero or more per reading | `db/measurement_store.py` |
| `ctx.activity_records` | Declared, never assigned | `run/context.py:71` |

Read side: `service/use_cases/documents/activity_queries.py` projects
`measurements` and their attributions, so the API displays an unassociated
reading directly. The retired `activities` table, `activity_match` review kind
and the unused `match_activities()` matcher no longer exist.

## 3. The causes

### 3.1 The measurement is never minted (dropped at parse time)

`activity/table_scan.py` (one table evidence row) and
`activity/parsing/tables.py` (the table itself):

- A table row whose **first (label) cell is empty is skipped**
  (`tables.py` `_read_table_layout`), except in a transposed table, where a
  designation in a **column header** attributes the values below it
  (`tables.py:665-678` `_column_reference`).
- A row **shorter than a metric column** silently drops that column. No issue is
  emitted.
- A table whose header carries no activity signal is not an activity table
  (`_is_activity_table`).
- Fail-closed is **per declared cell, not per non-empty cell**
  (`tables.py:730-748` `_simple_activity_table_is_complete`): a cell that names
  a compound and prints one value is `expected` and must become a record.
  If `expected > 0`, `expected == len(records)` and `unreadable == 0`, the table
  is published; otherwise the whole table is refused with `complex_activity_table`.
- A cell that names **no compound**, or that holds **two readings merged into
  one**, is not `expected` and does not withhold the table: it is counted and
  reported with `activity_cells_unattributed` (`extraction.py:757-764`).
- A **US-style table** is read: the metric may be printed in the row *below* a
  spanning title row that names the assay (``β-arrestin assay (CHO …`` over
  ``L83S) IC50 ± [μM]a``), a value may carry an error term (``11.6 ± 3.7``, read
  as the mean), a censored reading keeps its comparator (``>100 (4%)``), and a
  compound number may come from a letter series (``A-1``, ``B-40`` — a compound
  key of its own, `compound_label_key`).
- An activity signal in an unsupported table layout → `unsupported_table_format`.
- A prose metric with no deterministically parsable value →
  `activity_value_unparsed`.
- A **page-split table** is read under the previous page's header — adjacent
  page only, same column count, first cell a designation, no header band — and
  published with a `table_header_inherited` issue citing both evidence rows
  (`table_scan.py`). A continuation-shaped row that cannot be read raises
  `complex_activity_table`; a table that prints its own header is never borrowed
  over.

### 3.2 The measurement exists but has no resolvable compound reference

`association.py` emits `compound_reference_unresolved` when
`normalize_reference_label(...)` yields `key is None`, a non-`compound`
`reference_type`, or `ambiguous`. Sources, per `activity/normalization.py`:

- free text / no reference at all (`key=None`, `type="unresolved"`);
- `Example N` (`type="example"`);
- a bare E-series label (`type="e_series"`) — `E\d+` is a **compound** token
  (`domain/patent.py`), not an example token; only explicit `Example E02` /
  `实施例E02` enters `@example:`;
- an ambiguous letter label such as `A` (`type="letter_ambiguous"`).

A configured positive-control label (`阳参化合物`, `阳性对照`, `reference
control`, … — `AppConfig.patent_rules.positive_control_labels`) keeps its
reading but deliberately stays unresolved: the rules do not mint a molecule
for a measured control.

### 3.3 The reference resolves to a compound key but no entry declares it — closed

This used to be the headline "attached to a number, no molecule" case. It no
longer exists as a report: `_declare_entry` declares the printed designation in
the space the print names, so the reading always has an owner — review pending,
because only the label vouches for it — and the entry pass resolves its
structure like any other. The `dangling_fact_reference` code was removed with
its last producer; what remains for review is the *structure*, reported per
designation as `molecule_label_unresolved`.

### 3.4 Several entries share the key and evidence cannot scope one

`association.py` emits `compound_entry_ambiguous` when the same 化合物N is
declared in more than one section and the measurement's evidence matches neither
section uniquely.

### 3.5 The entry exists but no molecule matches it

`association.py` resolves an entry to a candidate only when exactly one
unambiguous, non-rejected, non-Markush candidate with valid SQL evidence carries
the label. Failure modes and their codes:

| Condition | Code | Reported as |
|---|---|---|
| Several candidates share the key, and more than one of them *owns* it | `molecule_candidate_ambiguous` | issue |
| Candidate is rejected or Markush | `molecule_candidate_rejected` | in `RELATION_ISSUE_CODES`, currently never emitted |
| Candidate has no valid SQL evidence id | `molecule_evidence_unresolved` | issue |
| Candidate carries no verifiable label | `molecule_label_unresolved` | issue |
| **No candidate carries the designation** | `molecule_label_unresolved` (info) | issue |

`_candidate_label_keys` reads `candidate.properties`
(`ocr_labels_primary`/`ocr_labels`/`raw_label`/`normalized_label`/`label`/
`formula_label`) **and `candidate.name`**. A designation stored only in `name`
used to be invisible to every rule; the normalizer still decides what counts as
a designation, so a printed chemistry name yields no key.

### 3.5b The designation is disputed, so no pair is published

`association.py` emits `molecule_candidate_ambiguous` when two candidates print the
same designation (or one candidate prints two), and the entry keeps no structure.
The declared-example join (`entries._declared_structure_activity`) used to publish
the pair anyway from `molecules.name`, which is whichever label read arrived first;
`structure_activity` then contradicted the reading's own attribution and reached the
export. The issue now carries its `label_key` and the join withholds the
designation, so a disputed label produces no pair anywhere.

**A structure owns the designation its drawings agree on.** One structure can
arrive carrying several designations. The per-drawing record
(`properties.detection_designations`) lets the association count them: a
structure answers to the designation *most* of its drawings carry, and the
minority designation belongs to the compound the other drawings name. A
structure whose designations tie owns neither of them.

Measured on `US20210128561A1` (88 compounds printed twice): the entries that
carry a structure went 36 → 42, the ambiguous designations 9 → 3, and the
readings that own a structure 47 → 54 of 64. `CN119504738A` is unchanged —
14 readings, 7 attributed, compound 1 still unbound (its candidates tie).

**A structure the page names stays concrete.** `classify_structure_role` sends
a closed SMILES to `review_required` when the text around the crop reads like
Markush wording ("R1 means -H, -CH3 …"). A designation the **page's own text**
prints beside the drawing — recorded per detection in `properties.name_candidates`
with `source = "page_text"` — is the document's own statement about that drawing,
so such a structure is `complete`. A crop-window designation (a scheme label)
still triggers the review. Measured on `US20210128561A1`: readings that own a
structure 54 → **60 of 64**; `CN119504738A` unchanged.

### 3.6 The molecule is found but the persist gate drops it

`publish_document_facts` → `_derived_rows`
(`use_cases/documents/patent_facts.py:494-566`):

- `_measurement_has_activity` requires a reading and a named owner — the entry the
  reading cites **or** the structure it resolved to directly (`mol_id`).
- The resolved reference is mapped to a candidate through **both** identity spaces:
  canonical SMILES and `mol_id` (`:502-515`).
- `filter_persistable_candidates` (`persist/molecules.py:41-106`) then drops:
  `status == "rejected"`, `structure_role != "complete"`, no detections, a
  detection with `page is None`, or no `canonical_smiles`. An invalid/empty SMILES
  is `REVIEW_REQUIRED` (`detection/structure_role.py`), so a molecule whose
  SMILES failed to parse can never be `complete` and its activity is orphaned.
- Only the **first** measurement per candidate is persisted; further readings
  for the same molecule stay in the artifact and in SQL `measurements`.

### 3.7 A measurement can read `linked` with no molecule

See §1: `linking_status` is the presence or absence of any of the seven
relation codes on the measurement's `fact_id`. Entry-level `molecule_*` codes
are attached to the entry, not the measurement, so they never downgrade it. A
reading with a good `compound_entry_id` but `entry.entity_id = None` still
reports `linked` when its assay resolved, and `failed` when it did not — never
"no molecule".

## 4. The structural gap

There is no SQL surface that *requires* a structure: `measurements` stores a
printed reading with no structural requirement, and `measurement_attribution`
holds the optional `reading → structure` links. A reading whose structure was
identified reaches `molecules.activity` through either identity space in
`_derived_rows`; a reading whose structure was not identified stays in
`measurements` and `patent_facts.json`, and is reported for review.

What is **not** in the backend: an in-pipeline model step, a gap budget, a
`PatentGapLink` payload, or an `apply_gap_links` second pass. Those were removed
with the deterministic single-pass design (`patent_stage.py:206-207`:
`analysis_status="disabled"`, `extraction_mode="deterministic"`). Review is a
separate CLI (command-line interface) capability: facts and issues are read,
then `assign_attribution` / `propose_review` / `decide_review` write an explicit
decision. Nothing mutates a reading implicitly.

## 5. Observed cases (real input → real result)

| # | Input (verbatim) | Observed |
|---|---|---|
| A1 | `\| Compound \| IC50 (nM) \| EC50 (nM) \|\n\|---\|---\|---\|\n\| 1 \| 10 \| 20 \|\n\| 2 \| 5 \| 15 \|` | 4 measurements, 0 issues |
| A2 | `\| Compound \| IC50 (nM) \|\n\|---\|---\|\n\| 1 \| 10 \|\n\| 2 \| unreadable \|` | **0 measurements**, issue `complex_activity_table` — the whole table (including row 1) is discarded |
| A3 | `\| Compound \| Yield (%) \|\n\|---\|---\|\n\| 1a \| 82 \|` | 0 measurements, 0 issues (not an activity table) |
| A4 | `\| Compound \| IC50 (nM) \|\n\|---\|---\|\n\|  \| 10 \|\n\| 2 \| 5 \|` | 1 measurement (row 2 only) + issue `activity_cells_unattributed`: the empty-label cell names no compound, so it is left out and reported |
| A5 | `\| Compound \| IC50 (nM) \| EC50 (nM) \|\n\|---\|---\|---\|\n\| 1 \| 10 \|` | 1 measurement (IC50); the missing EC50 cell is silently dropped, no issue |
| A6 | `Compound 21 showed an IC50 of < 0.1 μM.` | 1 measurement, provenance `{reference_raw: "Compound 21", reference_key: "21", reference_type: "compound"}` |
| A7 | `The IC50 was determined to be 12 nM.` | 1 measurement with **`provenance = {}`** → §3.2 |
| A8 | `Example 5 showed an IC50 of 3 nM.` | `reference_type: "example"` → §3.2 |
| A9 | `Compound E001 showed an IC50 of 3 nM.` | `reference_type: "compound"`, `reference_key: "E001"`, `reference_type` is `compound` because of the explicit prefix (the key itself would be `e_series`) → §3.3 |
| A10 | `Compound A showed an IC50 of 3 nM.` | **`provenance = {}`** — the prose regex does not capture a single letter, so no reference at all |

Reference normalization (`normalize_reference_label`), real strings:

| Input | key | reference_type | ambiguous |
|---|---|---|---|
| `化合物20` | `20` | `compound` | False |
| `compound 20` | `20` | `compound` | False |
| `20A` | `20A` | `compound` | False |
| `A-1` | `A-1` | `compound` | False |
| `Example 20` | `20` | `example` | False |
| `E001` | `E001` | `e_series` | False |
| `## Compound E001` | `E001` | `compound` | False |
| `A` | `A` | `letter_ambiguous` | True |
| `\| IC50` | `None` | `unresolved` | True |

Association cases (one measurement + entries + candidates; the harness supplies
no sections, so `assay_method_unresolved` appears in every row and drives
`linking_status`):

| # | Setup | `compound_entry_id` | entry `entity_id` | issues |
|---|---|---|---|---|
| C1 | reference `化合物20`, no entries | self-declared `en1` (review pending) | None | `assay_method_unresolved`, `molecule_label_unresolved` (info) |
| C2 | no reference in provenance | None | — | `compound_reference_unresolved`, `assay_method_unresolved` |
| C3 | entry `20` exists, **no candidates** | `en1` | **None** | `assay_method_unresolved`, `molecule_label_unresolved` (info) |
| C4 | two entries share `20` | None | None | `compound_entry_ambiguous`, `assay_method_unresolved` |
| C5 | candidate with `name="20"` but empty `properties` | `en1` | **`CCO`** | `assay_method_unresolved` — the label in `name` resolves now |
| C6 | same candidate with `properties.ocr_labels=["20"]` + evidence | `en1` | **`CCO`** | `assay_method_unresolved` — resolves |
| C7 | candidate Markush | `en1` | None | no relation issue (Markush filtered before ownership) |
| C8 | two candidates carry `20` | `en1` | None | `molecule_candidate_ambiguous` |

## 6. Configurable rule inputs

Corpus-derived vocabularies and thresholds live in
`AppConfig.patent_rules` (`foundation/config.py`), not as literals in a parser:

| Field | Default | Governs |
|---|---|---|
| `positive_control_labels` | 11 zh/en strings | §3.2 positive-control rows |
| `assay_target_tokens` | 20 digit-free targets | target recognition beyond the digit-bearing token shape |
| `assay_heading_max_chars` | 45 | `sections.match_assay_heading` |
| `row_label_max_chars` | 32 | `tables._is_row_label` and the CJK designation shape |
| `grade_max_description_chars` | 40 | legend-vs-prose boundary |
| `grade_bound_window` | 24 | distance after an endpoint for its bound |
| `mass_tolerance_da` | 0.6 | printed-MS agreement |
| `reprint_scale` | 2.0 | structure re-render after a mass mismatch |
| `characterization_heading_lookback` | 24 | heading distance above a characterization line |
| `designation_patterns` | `[]` | additional compound token shapes (extend, never replace, the built-in grammar) |
| `designation_not_a_code` | `[]` | additional blocklist entries for code-shaped tokens |

Built-ins stay the default; configured values extend them. An untouched
settings file parses byte-for-byte as before.

## Reproduce

The cases above are pinned by the existing unit tests listed below; run them
directly rather than through an ad-hoc harness.

## Measured over the corpus (historical snapshot)

Earlier harness runs over the 13-document isolated corpus reported **310 entries,
63 with a structure, 247 unresolved, 52 measurements, 47 with a declared owner,
16 with a resolved molecule**, and 31 activity tables of which 6 parse. These
are dated observations, **not** a current rerun: the Patent stage has since
gained structure recovery, printed-mass promotion and name binding, and the
LLM-assisted passes they measured no longer exist. Treat the numbers as the
motivation for the rules, not as a recall claim.

## Existing tests

- `tests/unit/pipeline/test_activity_parsing.py` — A1/A2/A3/A4, prose with a
  reference, table evidence sharing, positive-control spellings.
- `tests/unit/pipeline/test_activity_normalization.py` — reference types, label
  key sharing, log-scale conversions, configured designation patterns.
- `tests/unit/pipeline/test_patent_stage.py::test_patent_stage_entries_survive_without_structures`
  — the entry-without-molecule case (C3) from the persisted side.
- `tests/unit/pipeline/test_patent_stage.py` — assay target recognition incl.
  digit-free targets (EGFR, PD-L1).
- `tests/unit/pipeline/test_cross_document_rule_stability.py` — the same rules
  over CN/IL/JP/US gold annotations.
- `tests/unit/routers/test_activity.py` — seeds `measurements` rows and their
  attributions by hand.

## Related

- [Pipeline contract](pipeline.md)
- [Known gaps](../../TODO/INDEX.md)
- [Patent extraction forms](patent-extraction-forms.md)
