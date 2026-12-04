---
name: patent-activity-binding
description: Take one patent document's activity readings to full structure-activity binding. Read the scoreboard from query_activities, read the patent's printed table as the reference frame, diagnose every unowned reading by its reported reason, adjudicate with page evidence, write the links in one validated batch, and report coverage. Use for "all active molecules", IC50/EC50/SAR tables, compound potency or activity datasets scoped to a document, and for requests to fix, complete or verify that a patent's activities are all linked to structures.
---

# Patent activity binding

One document, one loop: measure what the library stored → read what the document
printed → decide the residue → write it → re-measure → report. Reading and
repairing are halves of the same job, not two tasks; do not stop between them
unless the user asked for a read-only answer.

Rules you never break:

- **Values come from `query_activities`**, never from a printed table, Markdown,
  or a screenshot. The printed table is the reference frame — what the answer
  must cover — and never the value source.
- **A link you write says "this reading and this stored structure are the same
  compound".** If the evidence does not say that, it goes to the review queue.
- `method=agent` is outranked by a human link (`human > agent > rule`), so a
  later human decision costs nothing; a wrong agent link is silent data
  corruption.

## 第 0 步：先问 `explain_reading`

判断"这条读数为什么没有结构"不要靠拼图。`explain_reading(doc_id, measurement_id)`
一次返回六段：印刷了什么、引用空间是 compound 还是 example、哪些图带这个编号、
涉及哪些 compound entry、数据集给的理由及其输入、以及由此得出的下一步。它只读、
不裁决。只有当它说"图注几何"时才去查配对，说"entry 侧"时才去查关联，说
`designation_group_caption` 就直接按已声明缺陷处理，不要挑成员。

## The loop

1. **Resolve and check.** `resolve_document` for the exact `doc_id` (never invent
   one), then `document_read(part="info")` and look at `has_patent_facts`.
   - false + read-only session: stop and report that Patent facts must be
     produced first. Do not read around the missing facts.
   - false + writes allowed: `submit_patent_analysis`, report the run id. The CLI
     notifies the session when the run ends; then re-read.
2. **Measure.** `query_activities(doc_id, limit=1)` → `stats`. Record `total`,
   `attributed`, `unattributed`, `pending`, `unattributed_by_reason`. This is the
   scoreboard; never estimate it from the printed table.
3. **Find the printed table** (below) and establish what the document claims.
4. **Fetch the packet.** `get_binding_candidates(doc_id, limit=50)` and follow
   `next_offset` until `null`. Designations with `has_reading` come first.
5. **Triage by reason**, using the playbook below. Skip nothing silently: every
   unattributed reading must end as an agent link, or as a named gap with the
   page evidence that proves it cannot be linked.
6. **Decide** with the evidence ladder. Prefer document statements (product
   sentence, caption, printed mass) over geometry, and geometry over visual
   impression.
7. **Write one batch per document pass** (`assign_attributions`) — the batch is
   validated as a whole, so one bad decision cannot leave a partial pass looking
   finished.
8. **Re-measure** with step 2 and compare. If the number did not move, the
   decision was wrong or the gap is not what you thought: re-read the page
   before writing again.
9. **Record** the scoreboard before/after, the designations still open and why,
   and the evidence ids relied on, in `work_state` (a `decision` thread).

## Find the printed activity table first

`list_evidence` with `kind="tab"` and no page returns every printed table in the
document (follow `next_offset` until `null`). Read the table text and establish:

- how many activity rows the patent prints, and what the row-label column holds —
  `化合物N` and `实施例N` are different key spaces (one patent here prints
  `实施例34 → 化合物1A`), never assume they agree;
- which value columns exist (`IC50`, `Cmax`/`AUC`, `LC-MS`, …): a column the
  library has no metric for is a gap, not a row to drop;
- whether the table prints a **structure column** or an `LC-MS` column — that is
  the patent's own structure↔value relation, printed. Note it even when the
  library binds no structure to it.
- One table is usually **one evidence row per page fragment**, and each fragment
  repeats the header and drops the separator row. Join fragments by their header,
  not by counting rows: a structure table split over three pages looks like three
  tables.

Then call `query_activities` with the exact `doc_id`, no `min_value`/`max_value`
unless the user asked for a threshold, and `metric`/`target`/`assay_description`
only to narrow as asked. **Follow `next_offset` until it is `null`** — never claim
completeness while it is non-null, and never stop because `truncated` was false
on one page while another page was requested.

**Compare the two, row by row.** For every printed row say whether the library
stores it; for every stored reading say which printed row it came from. A printed
row with no stored reading is a gap to name, never a value to recover from the
table. The issue codes (`get_patent_result(collection="issues")`) say why:

- `activity_cells_unattributed` — cells that became no reading (no compound
  beside them, or two readings merged into one cell);
- `complex_activity_table` — the table was refused whole;
- `table_header_inherited` — the row was read under the previous page's header.

A document with zero rows has zero stored readings, which does not by itself
prove the patent reports no activity.

## The packet: `get_binding_candidates`

It assembles "designation → candidate structure" so you do not read raw evidence
row by row. It is read-only and decides nothing.

| field | content |
|---|---|
| `readings` | every reading: designation, value, unit, page, `attributed`, `reasons` |
| `designations` | per designation: `label_raw`/`label_key`, `pages`, `context_types`, `has_reading`, `reading_ids`, `candidates`, `attribution`, `nearby_structures` |
| `candidates[]` | `mol_id`, `label_keys`, `label_sources` (`page_text` > `crop`), `designation_counts`, `owns`, `page`/`bbox`, `detection_score`, `formula`/`exact_mass`, `mass_check`, `entry` (`structure_status`) |
| `review_items` | pending human items (incl. `designation_unbound`) |
| `table_cells` | in-table `[MOL:n]` tokens and page (token→molecule mapping is not persisted) |
| `unlabeled_structures` | every drawing without a label, unfiltered |

`designations` is paged (`next_offset`); `readings` is the whole document. Follow
`next_offset` before claiming a designation does not exist.

## Triage by reason

`unattributed_by_reason` selects the playbook. Misreading it is the most common
wasted pass.

| reason | means | what fixes it |
|---|---|---|
| `label_not_read` | no stored structure carries that designation; unlabelled drawings exist near the reading | find the drawing, prove it is the compound, link it |
| `structure_detected_unmatched` | a drawing *does* carry the designation, but the reading's entry did not bind | the candidate list already has it — check `owns`, then link |
| `designation_without_structure` | the document names a compound it never drew | prove absence on the page, then stop |
| `no_printed_designation` | the reading names no compound (`阳参化合物`, a WO patent number) | not a compound of this document; stop |

Before concluding anything about a designation, check the two questions that
explain most failures: **was the same compound printed twice** (a patent lists
its compounds in two places, and the second print is not a second compound), and
**did another drawing steal the name** (a molecule row keeps the first name
written for its SMILES).

### `structure_detected_unmatched` — usually already decided

Link `measurement_id → candidates[0].mol_id` when:

- `owns: true` and there is exactly one candidate, or
- several candidates share one canonical SMILES (duplicates from two printings), or
- `label_sources` contains `page_text` (the page printed the number there) and
  the others are crop guesses.

If two *different* structures both own the designation, the page is ambiguous —
`inspect_visual(page_molecules, page=…)` on that page decides; if it does not,
leave the review item.

### `label_not_read` — the drawing exists, its number did not

This is where agent work replaces a rule that cannot exist. The packet's
`designations[].nearby_structures` lists the unlabelled drawings printed on the
reading's own pages. Find the right drawing with, in order:

1. **A printed mass.** `verify_structures` reports `printed_ms` and
   `mass_check: match` per structure at the document's own 0.6 Da tolerance. A
   printed `MS … [M+H]+` matching one unlabelled drawing is strong evidence — the
   patent printed the compound's mass next to it.
2. **The synthesis section.** `search_evidence("实施例19")` / the compound number
   finds the section that prepares it; the drawing inside that section is the
   product. `inspect_visual(page_text, page=…)` shows the caption.
3. **The page itself.** `inspect_visual(page_image, page=…, region=[x0,y0,x1,y1])`
   (PDF points) on the drawing's box: read the label the pipeline could not.

If the drawing carries a caption your reader can see but the library has no label
for, that is still a printable link: the reading and the drawing are the same
compound by the document's own layout. Link it and cite the structure evidence id.

**Two drawings for one designation** (a cis/trans pair printed as
`19-P1 or 19-P2` under a shared `19`) is not one compound. Do not pick one
silently; the review item carries the pair, or the pair is genuinely the substance
the reading measured. Say which you concluded and why.

### `designation_without_structure` / `no_printed_designation`

**First: is the token even a compound?** A CN table often cites `实施例 44` in a
column whose header still says `化合物编号` — the example space, not the compound
space. `query_activities` reports `reference_type`; if it says `example`, the
reading belongs to the compound that example *prepares* (`得到 33.75mg 化合物44`),
not to compound 44 of the same number. Read the example's own page before
concluding anything about binding.

**A caption naming several designations is not a gap.** `1-P2 or 1-P1 or 1-P3 or
1-P4` under four stereoisomer drawings, or `I-233-A、I-233-B、… 中的一个或两个`, is
a set the document declares interchangeable. MBForge reports it as
`designation_group_caption` and deliberately does not bind it
(`docs/known-limitations.md`). Do not hand-pick a member to "close" it.

Prove it, do not infer it. Locate every page the designation is printed on
(`search_evidence`), open those pages, and confirm no structure is drawn for it.
Then it is a document gap, not a pipeline gap: report it and move on. A positive
control, a comparator patent number, or a value with no compound beside it is
never linkable, and inventing a structure for it is the worst outcome of this
workflow.

## Evidence ladder

Strongest first; stop at the first rung that settles it. The R-rungs are the fast
paths that cover most readings — they need no page image.

| rung | evidence | use |
|---|---|---|
| R1 | the document states the relation: `实施例29 … 得到55mg化合物29`, a compound table row pairing designation with a structure column | link |
| R2 | a printed mass matching the structure (`mass_check: match`, `designation_settled_by_printed_mass`) | link |
| R3 | a printed caption/heading beside the drawing (`label_sources: page_text`, or visible in `page_image`) | link |
| R4 | section locality: the drawing sits inside the section that prepares the compound | link |
| R5 | geometry only (`crop` label, nearest drawing) — **weakest**, use only when nothing above contradicts it | link + say so |
| R6 | still ambiguous after R1–R5 | `inspect_visual` (`page_image`/`page_molecules`) and judge |
| R7 | still unresolved | hand to a human (review item) |

Duplicates and ties resolve before geometry: one canonical SMILES repeated across
candidates is a de-duplication (R2), `page_text` beats `crop` (R3),
`designation_counts` majority (`owns`) beats a single stray guess (R4).

## When the structure itself is missing

`label_not_read` and `structure_detected_unmatched` can both mean the same thing:
the drawing was recognized, the designation was printed, and no `molecules` row
exists because the Markush role gate withheld the drawing (its neighbouring prose
mentions R-groups or a generic formula, normal in a CN example section).
`get_binding_candidates` shows it as `entry: structure_status: missing` with
`owns: true`, and `search_molecules` finds only the intermediates.

That is not a decision — it is a promotion:

1. Read the drawing's evidence (`verify_structures`, `inspect_visual`) and confirm
   it is a closed structure with a printed designation, not a generic scaffold. A
   scaffold, a fragment with a dummy atom, or a rejected structure must never be
   promoted.
2. `promote_structure(doc_id, smiles=… | evidence_id=…, reason=…)` stores that one
   drawing as a concrete molecule and records the reason on it. It is idempotent.
3. `assign_attributions` the readings, or re-run Patent (the entry now binds by
   rule, which is cheaper for many readings on one compound).

Do not re-run Extract to fix a withheld drawing: the role gate would withhold it
again unless the document prints the same number on two or more drawings of it
(which `classify_structure_role` already treats as the document's own naming).

## 同号多次印刷不是歧义

一份专利把同一个化合物印在很多地方（权利要求清单、实施例方案、活性表引用），
这是常态，不是冲突。看到同一编号有多张图时：

- 先确认它们是不是**同一个实例**：同一结构的多次印刷在库里是一个 molecule，
  两张图都指向它即可，不要按"候选太多"处理；
- 如果两张图的结构式不同，那么"哪一张是这个编号"由**制备它的那个实施例所印的
  LC-MS** 决定（实测 CN121717757A：`I-266-A` 权利要求图 572.2、实施例图 558.16，
  实施例26 印 `(M+H)+ = 558.0` → 取 558.16 那张）。这条已经写进 association
  （`designation_settled_by_printed_mass`），所以先看它有没有替你判；
- 只有"没有 MS、或两者都在容差内"才轮到人。

## 先确认管线已经能做什么

下面这些以前需要人工补，现在由确定性规则处理，遇到时先重跑而不是先动手：

| 症状 | 现在的处理 |
| --- | --- |
| 图注被读成 `1-2` / `1-273-A`（首字符 1/I 混淆、无字母） | `figno` 图注按指代接受，`1`/`I` 用系列字母还原 |
| 图注印在图的**上方**（p32 那种网格） | 居中的图注上下皆可，第一遍仍按惯例优先 |
| 编号只在同一结构的多张图上出现、周围散文是 R 基定义 | 角色门放行（印两次 = 文档自己的命名） |
| 一编号两结构 | 印刷 MS 定夺（见上） |

重跑 Extract 只在**标签规则**是原因时才值得（它要几分钟到十几分钟，且会重新
OCR 整篇）。归属/结构判断一律用能力写入，不靠重跑。

## Read the page before you judge it

- `inspect_visual(action="page_text")` returns the page's text blocks with their
  positions and the layout producer's reading order — how the document prints its
  compound numbers and names, and where.
- `inspect_visual(action="page_image")` renders the page. Look at it: a compound
  list prints its number in the gutter beside the drawing, and no coordinate
  arithmetic says so as clearly as one look.
- `inspect_visual(action="page_molecules")` re-runs MolDet + MolParser on one
  stored page and returns every structure with its box. Persists nothing, costs no
  re-ingest — the cheap instrument for "is this the same molecule as the one on
  the other page?".
- `inspect_visual(action="molecule_image")` renders a SMILES. Use it when two
  recognised structures differ and the difference decides an attribution.
- `verify_structures` reports every recognised structure with formula, mass,
  printed designation and the compound entry that owns it — where to see whether
  a designation was bound to the right drawing.

## Write the decisions

`assign_attributions(doc_id, decisions=[…])` — mutating, needs the capability
token. Payload per decision: `measurement_id`, `mol_id` (the candidate's
`mol_id`, i.e. its canonical SMILES), `evidence_id`, `confidence`. It validates
every reading and every molecule before writing anything (a missing reading or an
unpromoted structure fails the whole batch rather than half-writing it), and
writes `method=agent`, `review_status=accepted`, immediately effective.

- R6 decisions after looking at the page write the same way, with `evidence_id`
  pointing at the structure evidence you looked at.
- A reading with several `mol_ids` keeps all candidates: say the attribution is
  contested, never choose one silently.
- **Do not** use `propose_review` on a `measurement` target — `ai_review` is
  record-only there (`RECORD_ONLY_TARGETS`), so confirming writes nothing.
- Human/agent links survive a re-run of Patent as long as the reading still
  exists, so a repeated write only produces duplicate `method=agent` rows.
- Compound-name → structure conversion is a recorded TODO and **not available**;
  do not assume it works. The `[MOL:n]` table tokens are not persisted as
  molecule mappings — the packet reports the token, not a structure.

## Handing a gap to a human

The Patent stage already queues one `designation_unbound` review item per reading
with no structure (`patent_facts.py`, `_queue_unbound`), each with the structures
drawn near it. Confirm that item — it writes `measurement_attribution` with
`method="human"`. Hand the person a deep link with the marker
`[[ui:review:designation_unbound:<item_id>]]`; `ReviewCenter` seeds its filters
and selection from the route parameters and resolves an id that is not on the
first page. Never write a URL yourself.

Check the candidate list before pointing at an item: a candidate set that does not
contain the structure the crop evidence names is not confirmable, and the fix
belongs in the pipeline, not in the review center.

**The queue is a worklist, not a history.**

- A reading bound by a later pass has its `designation_unbound` item closed
  automatically; **do not** re-explain or "reopen" a closed item.
- `review_required` items are **drawings the role gate withheld**: exactly the
  `promote_structure` objects, not "no structure". Look, promote, then
  `assign_attributions`.

## Report

Coverage first, then per molecule.

| field | source |
|---|---|
| compound label / designation | `reference_raw` / `reference_key` |
| molecule id | `mol_ids` / `molecules[].mol_id` |
| SMILES | `molecules[].smiles` |
| printed name | `molecules[].name` |
| assay/target | `assay_description`, `assay_type`, `target` |
| metric and value | `metric`, `value`, `unit_original`, `operator` |
| qualitative result | `qualitative_label`, `qualitative_raw` |
| location | `page_num`, `table_idx`, `row_idx` |
| provenance | `evidence_ids` |
| status | `attributed`, `review_status`, `reasons` |

Group readings by `mol_id` for a molecule-level answer but keep each reading under
its molecule; a reading with `attributed=false` is **not** a molecule — report it
separately as an unattributed reading. Group by assay when a molecule has readings
from multiple assays. Never compare values with different units or metrics; keep
the original value and unit next to the canonical value.

State the gap in the same answer: which printed rows have no stored reading, which
stored readings own no structure and why (`unattributed_by_reason`), and — when the
patent prints a structure column — that the printed structure↔value relation
exists in the document but is not bound in the library.

## When the counts move under you (measure before you fix)

Three extraction runs of one PDF have produced three different detection
geometries on CN121717757A. So:

- Never compare a scoreboard across a reingest without naming the document and job id.
- `reingest_document` re-mints measurement ids: human/agent attributions do NOT
  survive it. Re-apply them, or fix the label path first and reingest once.
- A change that only touches labelling needs a re-extract (`reingest_document`);
  a change in the association/characterization rules needs only
  `submit_patent_analysis`. `submit_extraction` on an existing document fails
  closed with "source evidence batch is immutable".

## Verify a rule at the function level before touching the pipeline

Every "the pipeline loses my designation" report so far has been answered by
calling the rule directly on the text the page prints, in seconds, without a
re-run:

```python
from mbforge.service.pipeline.activity.parsing.tables import _parse_simple_activity_table
for r in _parse_simple_activity_table(md, 0, 94, default_target=""):
    print(r.reference_raw, r.reference_key, r.reference_type, r.value_canonical)
# or, for the example chain
from mbforge.service.pipeline.patent.rules.entries import extract_entries_from_body
from mbforge.service.pipeline.patent.rules.characterization import declared_product_labels
```

If the function returns the right thing, the defect is in the *plumbing* around it
(section kind, evidence scope, which stage owns the value) — and only then is a
re-run worth its ten minutes.

## Label geometry: where captions actually sit

The four bands that decide whether a printed number attaches to a drawing, in the
order the matcher tries them, all in top-down page coordinates:

1. **Head band** — `top ± 15% of the drawing's height`. A compound list prints the
   number above its drawing.
2. **Foot band** — `bottom − 12% … bottom + 16 pt`. A synthesis scheme prints the
   number under the drawing.
3. **Inside the box's lower half** — when the detector box grew over the caption
   (`1-256-A` sat 0.9 pt above the foot band). A print in the *upper* half is a
   substituent label and must not attach.
4. **Inside the columns but above the drawing** — a table row of captions. Without
   this only the outer two columns of a four-drawing row keep their numbers.

A print inside the drawing's columns is not automatically a foot caption. If a row
loses only its *inner* columns, this is the bug, not the OCR.

## Series spelling: `1-256-A` and `I-256-A` are one compound

The layout reads the series head `I` as the digit `1` often enough that a drawing
is captioned `1-256-A` while the activity table cites `I-256-A`. Both spellings are
legal keys and a candidate answers to all of them; a bare number or a chemistry
name gains nothing. When a designation "has no recognized structure", check which
spelling the drawing carries before believing it.

## Traps

- **The reading order is not the compound numbering.** The layout producer reads a
  two-column page row by row across the columns, while a patent numbers its
  compounds column by column. "The numbers ascend in reading order" is not a
  binding rule.
- **A number beside a drawing is not necessarily beside *that* drawing.** In a
  two-column list the number sits in the gutter, almost as close to the
  neighbouring column's drawing as to its own.
- **One molecule may be printed twice.** Two drawings of the same compound are not
  a conflict — compare formula/mass before calling the page ambiguous.
- **A stored structure is keyed by canonical SMILES.** `assign_attributions`
  `mol_id` is that SMILES, not a display name.
- **A Markush scaffold is not a compound.** `structure_kind: markush` (a SMILES
  with `*`) never owns a finished compound's reading.
- **The same number in two key spaces is not the same thing.** `实施例5` and
  `化合物5` are different identities unless the document says so; a link between
  them needs a printed product sentence or a shared drawing.
- **A cell may hold two readings** (`>100 (40%) >100 (45%)`): the layout merged two
  rows, and neither value belongs to the row without guessing.
- **`± SEM` is one value** (the mean), and `>100 (4%)` is one censored reading with
  its inhibition percentage.

## Failure rules

- `get_binding_candidates` is an accelerator, not a prerequisite: if it is not in
  the active tool list (an older session), read `list_evidence` +
  `verify_structures` and do the same comparison by hand. Do not use its absence
  as a reason to skip the binding question.
- If `query_activities` is not in the active tool list, say the capability is
  unavailable. Do not fall back to OCR, Markdown tables, or evidence search for
  *values*. Reading the printed table for the reference frame is not a value
  fallback and stays allowed.
- If a field or identifier is absent from tool output, say it is unavailable.
  Never infer a number or SMILES from page text or pixels.
- Never present a pending or rejected reading as an accepted fact; show its
  status.
- Never claim completeness while `next_offset` is non-null.
