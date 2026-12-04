# Same invention, different offices: detecting patent families before parsing

Status: measured 2026-11-16 on the 54-PDF sample corpus
(`03-patent/file`, 9166 pages, CN 6 / IL 4 / JP 3 / KR 1 / TW 2 / US 15 / WO 23).
No pipeline change; probes are in `.tmp/ocrbench/`.

## The problem the library does not solve yet

`doc_id` is the SHA-256 of the file bytes and `file_name` is unique, so a
byte-identical re-upload is rejected at import ("Duplicate content; returning
existing document"). That catches one case only. What actually repeats is a
**family**: one applicant filing the same invention in several offices. The
members are different bytes, usually a different language and layout, and they
each cost a full Extract pass. In this sample, 30 of 54 documents belong to 13
families, and keeping one member per family would avoid **17 of 54 documents and
2744 of 9166 pages, 30% of the corpus**.

## What works: the printed family numbers

Every front page prints application and priority numbers, and those numbers are
language-independent digits. One page of OCR plus a small set of shapes is enough
to link a document to its family:

| shape | example seen on a front page |
|---|---|
| PCT application | `PCT/IB2020/060123` |
| US series (provisional / non-provisional) | `63/680,833`, `19/183,555` |
| CN application | `202411170488.2` |
| JP application | `特願2025-32508` |
| KR application | `10-2024-0196154` |
| EP application | `EP21165123.4` |
| TW application | `第114129980號` |

Rules that put two documents in one family: they share at least one normalised
(digits-only, 7+ digits) identifier, and that identifier is not the document's own
publication number. The relation is transitive, so a member that claims three
priorities bridges its siblings (`IL292693A` + `IL327903A` + `WO2021092264A1`).

Measured on the corpus (`family_probe.py`, `family_rules.py`):

- 13 families covering 30 of 54 documents; 47 of 54 documents yield identifiers
  from a single OCR'd front page;
- every link is backed by 1–5 shared numbers, and spot-checking them shows real
  priority claims (e.g. `TW202623812A` and `WO2026033047A1` both claim US
  provisional `63/680,833`; `CN119504738A` and `WO2025044946A1` share four CN
  priority numbers);
- cost: one page rendered and OCR'd, ~0.7 s, against ~1.2 s/page for a full
  Extract — 0.3% of a 200-page document's parse.

### Two traps this measurement hit

1. **`\b` does not exist between a CJK character and a digit** — both are `\w`.
   `美國63/680,833` therefore never matched a `\b(?:6[0-9]|…)/…\b` pattern, and
   the whole TW front page looked identifier-free. Use `(?<!\d)`/`(?!\d)`.
2. **CN/TW front pages print priorities in a different shape** than US/WO ones
   (`(66)本国优先权数据 202311089453.1`), so a US/WO-only pattern set silently
   drops every Chinese filing. With the fixed shape, three CN patents linked to
   their WO counterparts.

## What does not work: image similarity

The obvious OCR-free fallback — perceptual hashing of the front page — fails on
this corpus (`family_validate.py`):

| pair group | pairs | median pHash distance |
|---|---|---|
| known family pairs | 16 | 26 bits |
| unrelated pairs | 1415 | 26 bits |

No separation at all: patents share a front-page template, and family members are
usually re-typeset or re-scanned, so the drawings and layout differ. A threshold
of ≤12 bits catches 3 of 16 family pairs while 158 unrelated pairs also fall
under it. Image hashing is not a duplicate signal here.

## Design for the library

**Implemented 2026-11-28**: steps 1–2 now run on the import path
(`service/use_cases/documents/family.py`, called from
`LibraryStore.add_document` and again at the end of Extract for scans). Steps
3–4 are the policy this section already stated and stay unchanged.

1. **At import, before Extract** — render page 1, OCR it (one page), extract the
   identifiers, and store them on the document row with the family key. The
   import response then carries the likely family, not just a doc_id.
2. **Check order** — exact bytes (already) → shared identifier (new) → text
   similarity, only for documents that carry a text layer and only as a
   tie-breaker.
3. **Never skip silently.** A shared priority means shared *subject matter*, not
   identical content: a US continuation can carry different claims, and a JP/TW
   member often adds an activity table the WO lacks. The safe action is to link
   and show the family, then let a human (or a page-scoped rule) decide what is
   genuinely redundant — e.g. parse the member's example and table pages only.
4. **Cheap and local** — the check needs one page render and one OCR call, both
   already available; no network, no metadata provider, no model download. An
   INPADOC/docdb family id would be more authoritative but requires an external
   service, which this workbench does not have.

**Settled 2026-11-28**: the link *annotates*, it does not skip. Every member is
still queued for Extract. Deciding which member to parse — and preferring one
with a native text layer over a scan, since the office's language matters less
than whether the text is machine-readable — is a human or agent decision made
from `family_of`, not an automatic drop. Measured: of the three JP/TW siblings
that would replace a scan, `WO2021092262A1`, `WO2026033047A1` and
`WO2025163461A1` all carry **zero** native text, so "import the English member"
does not by itself buy a text layer.

## Reproducing

```bash
# one front page per PDF, cached to .tmp/ocrbench/family_page1.json
.venv/Scripts/python.exe .tmp/ocrbench/family_probe.py "C:/Users/10954/Desktop/MRGPRX2/03-patent/file"
# iterate the link rules on the cache (no OCR, no GPU)
.venv/Scripts/python.exe .tmp/ocrbench/family_rules.py
# separation test for the image-hash fallback + page savings
.venv/Scripts/python.exe .tmp/ocrbench/family_validate.py "C:/Users/10954/Desktop/MRGPRX2/03-patent/file"
```

# A family is the same invention, not the same content

Measured on the 13 families above, page counts per family member:

| family | members (pages) | spread |
|---|---|---|
| IL292690A / JP2025148482A / US20260027089A1 / WO2021092240A1 | 185 / 176 / 100 / 189 | 1.9× |
| TW202237124A / WO2022111473A1 | 455 / 138 | 3.3× |
| JP2023544789A / WO2022073904A1 | 400 / 456 | 1.1× |
| CN120118069A / WO2025119372A2 | 103 / 93 | 1.1× |
| US20240366606A1 / WO2023039448A1 | 73 / 156 | 2.1× |

So one invention occupies 73–456 pages depending on the office. What is shared
and what is not:

- **Shared**: the disclosure filed on the priority date — description, examples,
  compound tables, drawings. That is why a family member is a legitimate source
  for structures, activities and synthetic routes.
- **Not shared**: the claims (a US continuation or CIP can claim different scope,
  and a CIP adds matter that the parent never disclosed), the front matter and
  formalities, the translation quality (JP/CN/TW members are official
  translations of the same text, re-typeset), and per-office example numbering.
  A member can also add an activity table the reference member lacks.

Consequence for the pipeline: a family link is an **annotation plus a reuse
hint**, never a licence to skip. Dedupe at section level ("this description /
example set is the same as the reference member's") and re-read the parts that
differ — claims pages and any example pages the reference lacks. Skipping the
whole document silently would drop exactly the content that distinguishes the
filings.

# Retrieval: finding the patents for a target

Reachability measured from this workstation on 2026-11-16 (HTTP status, no key):

| source | status | meaning |
|---|---|---|
| `ops.epo.org` | 403 | host reachable, needs a free OAuth key |
| `worldwide.espacenet.com` | 403 | reachable, needs a browser session |
| `patentscope.wipo.int` | 302 | reachable, JavaScript search |
| `www.lens.org` | 405 | reachable, needs an account key |
| `www.j-platpat.inpit.go.jp` | 302 | reachable, JavaScript |
| `patents.google.com`, `patft.uspto.gov`, `search.patentsview.org` | unreachable | blocked or retired |
| `www.xjishu.com` | 200 | reachable Chinese full-text mirror |

Tiered design, cheapest reliable path first:

1. **Query construction from our own corpus.** The front pages of the 54 sample
   patents name the classification neighbourhood, so the query does not have to
   be guessed: `C07D471/04` (19 documents), `C07D401/12` (18), `C07D487/04` (16),
   `C07D401/14` (11), `A61K31/519` (17), `A61P17/00` (17), `A61P37/08` (10),
   `A61P29/00` (14), `A61P17/04` (9). Text terms: `MRGPRX2`, `MrgX2`,
   `MAS-related G protein-coupled receptor X2`. Expected output: a candidate list,
   not documents.
2. **Bibliographic lookup and family collapse.** EPO OPS `published-data/search`
   accepts CQL (`cpc=C07D471/04 and txt=MRGPRX2`, `pa=` for applicant) and the
   `family` endpoint returns the DOCDB family, so candidates can be collapsed
   before any download. Free tier covers a full corpus sweep.
3. **Fallback without a key.** PATENTSCOPE or Espacenet driven headlessly, or an
   exported number list from any UI the owner already pays for (incoPat,
   智慧芽, CNIPA). The script should accept a plain number list — that path needs
   no credentials at all.
4. **Family dedupe that survives missing metadata.** The page-1 priority keys
   above (`family_probe.py`) work on downloaded PDFs, so they cover a source that
   returns numbers but no family id.
5. **Ingest.** Download the PDF, `import_pdf` (auto-enqueues Extract → Markdown),
   and record provenance with the document: query string, source, retrieval date,
   family id — otherwise a corpus built this way cannot be reproduced.

Cost: one metadata call per hit, one page OCR per downloaded PDF for the family
key, and the usual parse only for the members a human decides are not redundant.

## Implementation: `scripts/patent_search.py`

Status 2026-11-16: written and verified offline; **no live query has been run** —
`ops.epo.org` answers but requires a free OAuth key, and the OPS CQL dialect is the
one part only a live call can confirm.

```bash
export EPO_OPS_KEY=...   EPO_OPS_SECRET=...      # https://developers.epo.org
python scripts/patent_search.py --target MRGPRX2 --dry-run          # prints the CQL
python scripts/patent_search.py --target MRGPRX2 \
    --out .tmp/mrgprx2-candidates.csv --numbers-out .tmp/mrgprx2-numbers.txt
```

What it does:

1. builds CQL from the target terms, the corpus-derived classification set and an
   optional applicant/date filter (`--dry-run` prints exactly what would be sent);
2. pages `published-data/search` 100 records at a time, and reads each hit's
   `@family-id` — that is the DOCDB family, so the collapse needs no second call;
3. collapses to one row per family (a hit without a family id stands alone), with
   the representative publication, title, applicants and filing date from
   `published-data/publication/docdb/{CC}.{NUM}.{KIND}/biblio`;
4. writes the candidate CSV and, with `--numbers-out`, the flat publication-number
   list that the manual download path consumes;
5. caches every response under `.tmp/ops-cache`, backs off on 403/429 with the
   `X-Throttling-Control` reason, and refuses to invent credentials.

What it deliberately does not do: download PDFs (OPS serves full-text images for
EP only, and the hosts that serve US/CN/JP PDFs are unreachable from here — see
the reachability table), or call `import_pdf` itself. The handoff is the number
list: fetch the PDFs through whatever source the operator can reach, then import
them; the page-1 priority check above then merges them into families independently
of whether that source returned family metadata.

Still unverified, in order of risk: OPS CQL accepts `cpc=` without an `=` family
prefix, `Range` paging works as assumed past the first page, and the biblio JSON
nesting (`exchange-documents` → `exchange-document` → `bibliographic-data`) holds
for DOCDB publications. The first live run answers all three; the code raises a
clear error rather than writing a partial CSV.
