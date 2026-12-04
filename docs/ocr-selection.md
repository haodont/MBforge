# Page-text OCR: engine selection and the accuracy knob we kept

Status: measured 2026-11-13; production stays on `PP-OCRv6 small` (RapidOCR,
torch/CUDA, 2 px/pt render). One guard was added to `page_text.py`; nothing else
in the pipeline changed.

This note records why the pipeline does **not** adopt a newer OCR engine, so the
question does not have to be re-litigated from vendor claims. Vendors compare
against PP-OCRv4; the pipeline runs PP-OCRv6, so every candidate was measured on
our own pages with our own scoring.

## Question

With page layout held fixed (the production Hiro-Layout boxes at 2 px/pt), does
swapping only the recognizer improve the text that becomes `SourceEvidence.raw_text`?

## Corpus and scoring

- 9 pages from the three library patents that carry a PDF text layer
  (CN119504738A, CN120118069A, US20210128561A1). The other CN patents are pure
  scans, so they cannot be scored at character level.
- 152 layout text regions; 127 have non-empty native text to compare against.
- Three layers, each closer to "is the content right":
  1. **Characters** — edit distance against the native text clipped to the region
     box, whitespace dropped and typographic variants folded (U+2011, full-width).
  2. **Formula semantics** — UniRec emits sub/superscript as LaTeX while RapidOCR
     emits flat digits, so hypotheses are de-markup'd before comparison; otherwise
     markup is scored as error.
  3. **Mass referee** — a `Chemical Formula / Exact Mass` line states its own
     answer: parse the recognized formula, compute its monoisotopic mass, compare
     at the patent's own 0.6 Da tolerance. This is the only judge that does not
     depend on the (OCR-derived) native text layer, which is self-consistent on
     just 2/5 of those lines.

## Results

| engine | micro acc | exact | digit recall | unit tokens | LaTeX left | ms/region |
|---|---|---|---|---|---|---|
| **PP-OCRv6 small (production)** | **98.6%** | 61.4% | 98.3% | **100%** (25/25) | 0% | **38** |
| PP-OCRv6 medium | 98.5% | 56.7% | 98.6% | 100% (25/25) | 0% | 63 |
| UniRec-0.1B (OpenOCR, fp32) | 98.1% | **62.2%** | **98.7%** | 84% (21/25) | 19% | 1821 |

Head-to-head by region: medium 18 wins / 10 losses / 99 ties against small;
UniRec 26 / 12 / 89. UniRec's wins are spacing and subscript semantics; its
losses are content.

Molecular-formula lines, judged by the printed exact mass:

| source | matches |
|---|---|
| native text layer | 2/5 |
| PP-OCRv6 small | **5/5** |
| PP-OCRv6 medium | **5/5** |
| UniRec-0.1B | 2/5 |

Examples of content errors that matter, confirmed against the page:
`0.376 mmol` → `0.376 mm`, `Method D` → `Methad`, `C7H5F2N3` → `C7H3F2N3`,
`C8H6N4` → `CgHgN4`.

Low precision is not a rescue: INT8 dynamic quantization shrinks the decoder
554 MB → 139 MB and runs at 682 ms/region, but the output degrades to
`[0285]` → `[0280]`, `5g` → `20-氨吡啶`, and micro accuracy falls below zero
(more insertions than the reference length). bf16 has no runtime switch in
onnxruntime and no headroom to exploit: disabling TF32 leaves throughput
unchanged (54.1 → 55.2 tok/s), i.e. the decode loop is not compute-bound.

A hand-written ORT decode loop (in-graph `ArgMax`, device-resident double-buffered
KV cache) reproduces the reference output character for character at 5.9 ms/token
instead of 18.5 ms, and batching amortizes it to 1.16 ms per region-step
(~250–300 ms/region). That closes the throughput gap to 6–8× of production but
changes nothing about accuracy, which is why it was not adopted.

## The balance point

Every knob we can turn was measured; none has a knee:

| knob | result |
|---|---|
| render resolution 2.0 / 2.5 / 3.0 px/pt | 98.62 / 98.57 / 98.60% — flat (the detector already upscales the short side to 736) |
| model size small → medium | 98.62 → 98.54%, 1.65× slower |
| perfect engine mixing (oracle, free and errorless) | small\|medium +0.13pp, small\|UniRec +0.17pp |
| same-family CTC (OpenOCR RepSVTR mobile / SVTRv2 server), 424 line crops | 72.11% / 72.22% vs **72.94%** for production; exact match and digit recall both lower |

OpenOCR's detector also cannot serve region crops directly: fed the harvested
regions it returned no line at all for 29/152 of them (region accuracy 63.4%), so
the line-level comparison above uses identical line crops for all recognizers.

Conclusion: `PP-OCRv6 small @ 2 px/pt` is the Pareto point of the engines tested.
Escalating a second engine — even a free, perfect one — buys at most 0.1–0.2pp.

## What was adopted instead

`page_text.read_text_in_boxes` now retries a region the page-level detection left
empty, from that region's own crop upscaled 2× (`RapidOCROutput.boxes/txts`).
Measured motivation: one region in 127 lost its entire text this way — a lone
`[0324]` paragraph marker, which reads correctly once cropped.

The retry is bounded and observable: at most 8 regions per call, two consecutive
engine errors stop it, and one aggregated `warning` reports
`attempted/recovered/errors` plus the first error. A page pass that fails makes
every region look missing, so an uncapped retry would otherwise fan out one engine
call per region (and per table cell, which shares this function).

Remaining accuracy work, in priority order, is guard-level rather than
engine-level:

1. run the mass referee over `Chemical Formula / Exact Mass` regions at extraction
   time and send a mismatch to review instead of trusting the text;
2. join hyphenated line breaks by layout block instead of the current trailing-`-`
   heuristic (residual production errors are mostly `accord-ing` artifacts);
3. re-read regions that come back markedly shorter than their native text.

## Reproducing

Harnesses live in `.tmp/ocrbench/` (not versioned): `harvest.py` (layout boxes,
baseline and medium reads, native text, per-region crops), `unirec_run.py`,
`quantize_unirec.py`, `custom_generator.py`, `batch_probe.py`, `export_lines.py`,
`svtr_rec.py`, `compare.py`, `adjudicate_formula.py`. `REPORT.md` in the same
directory holds the full run log, including the three US-patent caveats: the
native text layer is itself OCR-derived, 29/152 regions have no native text, and
UniRec's own process crashed after 5–25 regions when run unsharded.

# Second candidate measured: Indra OCR (`datalab-to/indra` 1.1.2)

Status: measured 2026-11-16. Not adopted; production stays on `PP-OCRv6 small`.
Nothing in `src/` changed.

## What it is (read from the repo, not from vendor claims)

- Line detector + per-script CTC recognizers (`rec`, `rec_cjk`, `rec_rtl`,
  `rec_world`) + script router + orientation/reading-order heads, all ONNX
  Runtime, **no PyTorch, CPU by default**. Default model set ~76 MB (30 MB nets,
  46 MB n-gram LMs used to re-read low-confidence lines); the Latin recognizer is
  ~1.25M parameters.
- Code Apache-2.0, **weights a modified OpenRAIL-M**: free for research, personal
  use and companies under $20M funding/revenue, and *not* usable competitively
  with datalab's API. That is a licensing constraint the current RapidOCR stack
  does not carry and would need a legal decision, not a benchmark.
- Ships `mode=auto` (trust the PDF text layer where it passes sanity checks,
  OCR else), markdown/table-HTML assembly, block labels, reading order, a
  batch/`convert_many` path and a local viewer.

## How it was measured

Same corpus and scoring as above, so the numbers are comparable:

- **Line level** (line crops from `export_lines.py`, 424 scored lines, detection
  removed): `indra_lines.py` runs (a) `OrtOCR.recognize(crop, one_box)` — the CTC
  recognizer alone, the same contract as `page_text.read_text_in_boxes`, and
  (b) `OrtOCR(crop)` — indra's own detector on the crop, i.e. what a straight
  region-crop swap would get. `line_compare.py` scores both with
  `compare.score` and adds three patent-specific signals: `[0271]`-style
  markers preserved, roman numerals printed as letters (`式I`) preserved, unit
  tokens preserved.
- **Page level** (its own intended mode: whole page, own detector, own reading
  order, 200 DPI): `indra_pages.py`. Because indra reads the whole page while the
  production column covers only the harvested regions, the fair number is the
  *same-box* one: indra keeps only the lines whose centre falls inside a
  production region box, and both are scored against that region's native text
  (order-agnostic character multiset F1, same folding as `compare.py`).
- **Worth a mix?** `indra_mix.py`: confidence calibration, a best-of-two oracle,
  and picking indra only where its own confidence is high.

## Results

Line level, per document (micro accuracy = `1 - CER`, 424 lines):

| document | lines | PP-OCRv6 small | indra (rec) | indra (det+rec) | exact: rapid vs indra |
|---|---|---|---|---|---|
| CN119504738A | 82 | **99.2%** | 90.9% | 84.3% | 66 vs 37 |
| CN120118069A | 74 | **99.0%** | 92.1% | 90.1% | 49 vs 13 |
| US20210128561A1 | 268 | 64.6% | 64.3% | 62.1% | 20 vs 13 |
| all | 424 | **72.9%** | 70.9% | 68.3% | 31.8% vs 14.9% |

The US row is the caveat from before (its native text layer is itself OCR
output), so read it as "a tie on English", not as a win. On the two Chinese
patents — the input class the pipeline actually runs on — indra is 7–8 pp behind
and produces **half** the exact matches. Per-line CER: 20 indra wins / 139
losses / 265 ties against production.

Page level, same-box (character F1 against the region native text):

| corpus | chars | PP-OCRv6 path | indra whole page |
|---|---|---|---|
| 6 Chinese pages | 5493 | **98.8%** | 95.6% |
| 3 US pages | 11266 | 98.9% | 99.0% (tie) |
| all 9 pages | 16759 | **98.9%** | 97.9% |

Patent-specific token classes (line level, 424 lines):

| signal | PP-OCRv6 | indra |
|---|---|---|
| `[0nnn]` markers exactly preserved | **93.6%** | 87.7% |
| roman numeral kept as printed (`式I`) | 100% | 99.5% (reads `式1`) |
| unit tokens preserved (104 lines) | 66% | 65% |
| lines lost entirely | 0 | 0.2% (rec), **13.2% (det)** |

Confidence and mixing:

- indra's line confidence is **inverted** on this corpus: `conf ≥ 0.95` → 67.9%
  micro accuracy, `conf 0.90–0.95` → 79.0%. It cannot serve as a guard.
- Best-of-two oracle (free, errorless choice per line): 73.0% vs 72.9% for
  production alone — **+0.10 pp**, the same ceiling medium and UniRec already hit.
- Taking indra where `conf ≥ 0.95` gives 72.9% (no change); at `≥ 0.90`, 72.0%
  (worse).

Cost: 20 ms/line (recognizer only), 81 ms/line through its own detector,
0.6–0.9 s/page at 200 DPI on 8 CPU threads. That is not a throughput win over
production (686 ms/page on the GPU path), and it would add a second ONNX Runtime
stack to the same process that already loads MolDet/MolParser.

Failure classes that matter for us, seen on our pages: `式I` → `式1` (designation
changed), `[0271]` → `[0271` / `[0272】` / `[02731` (paragraph anchor changed),
one final character dropped on a subset of lines, isolated lines read as Khmer or
Latin garbage by the script router, and one line read as nonsense at conf 0.67
while correctly-detected lines sit at 0.95+.

## Verdict

Not a replacement and not a second reader: on Chinese patent text it is behind
production on accuracy, exact match, marker fidelity and empty-line risk, its own
confidence cannot rank its errors, and a perfect mix with it buys 0.1 pp. The
guard-level work listed above (mass referee, hyphen joins, short-region re-read)
still holds the remaining accuracy, and none of it needs a new engine.

Reproducing (isolated venv only — `pip install indra-ocr` pulls the CPU
`onnxruntime`, which would shadow the project's `onnxruntime-gpu` and break
hiro_layout's CUDA EP):

```bash
uv venv .tmp/indra-venv --python 3.12
uv pip install --python .tmp/indra-venv/Scripts/python.exe indra-ocr numpy pymupdf
# huggingface.co is refused on this host; the mirror and a writable cache are set by the scripts
.tmp/indra-venv/Scripts/python.exe .tmp/ocrbench/indra_lines.py --det
.tmp/indra-venv/Scripts/python.exe .tmp/ocrbench/line_compare.py
.tmp/indra-venv/Scripts/python.exe .tmp/ocrbench/indra_pages.py
.tmp/indra-venv/Scripts/python.exe .tmp/ocrbench/indra_mix.py
```

# Knob sweep at the production point (measured 2026-11-16)

The engine question is closed twice over (medium/UniRec, then Indra). This sweep
answers the other half: with `PP-OCRv6 small` kept, does any *setting* of it move
the text, at the same 2.0 px/pt operating point and the same Hiro-Layout boxes?

Everything below reuses `harvest.json` (9 pages, 152 regions, 126 with native
text) and `lines.json` (424 line crops). `baseline` reproduces the recorded
operating point exactly (98.62% micro, 61.4% exact), so the deltas are real and
not a harness difference.

Region level, `ppv6_sweep.py` (production page pass, one variable changed):

| variant | micro acc | exact | units | empty regions | note |
|---|---|---|---|---|---|
| **baseline** | **98.62%** | 61.4% | 100% | 1 | as production |
| `Det.box_thresh` 0.3 | 98.62% | 61.4% | 100% | 1 | +24 detected lines, no text change |
| `Det.box_thresh` 0.7 | 97.18% | 57.5% | 88% | 4 | drops real lines |
| `Det.unclip_ratio` 1.3 | 98.62% | 61.4% | 100% | 1 | identical |
| `Det.unclip_ratio` 2.0 | 98.64% | 61.4% | 100% | 1 | +0.02 pp, noise |
| `Det.limit_side_len` 1500 | 98.60% | 60.6% | 100% | 1 | upscales the page, no gain |
| `Rec.rec_img_shape` 3×64 | 98.49% | 56.7% | 100% | 1 | model is trained at 48 |
| assign by box overlap | 98.62% | 61.4% | 100% | 1 | identical |
| `Det.thresh` 0.2 / 0.5 | 98.57% / 98.62% | 60.6% | 100% | 1 | no gain |
| `Det.use_dilation` false | 98.56% | 60.6% | 100% | 1 | slightly worse |
| `Det.score_mode` slow | 98.62% | 61.4% | 100% | 1 | identical |
| `Det.limit_type` max @960 | 98.62% | 61.4% | 100% | 1 | identical |

Line level, `ppv6_tta.py` (424 crops, recognizer only, four looks at the same
pixels and the two selection rules a caller could ship):

| rule | micro acc | exact | digit recall |
|---|---|---|---|
| as-is crop | 72.93% | 32.1% | 81.4% |
| +2 px replicated padding | 72.94% | 31.1% | 81.5% |
| +4 px replicated padding | 72.90% | 30.2% | 81.4% |
| 2× upscaled crop | 72.86% | 31.8% | 80.5% |
| pick higher recognizer score | 72.93% | 31.1% | 81.4% |
| pick longer output | 72.93% | 31.4% | 81.4% |
| best-of (oracle, free and errorless) | 73.03% | 33.5% | 81.6% |

The 2× upscale changes the text on 55/424 lines — and is right on 7 of them and
wrong on 22. A perfect selector would be worth 0.10 pp.

Conclusion: detection post-processing, detection input resolution, recognition
input height, crop geometry and a second look at the same crop are all flat or
worse. The operating point is a local optimum on every axis we can turn, which
is what the region-level guard (`_read_missing_regions`) already assumed.

### Knobs not swept, and why that is not an omission

Four dials exist in the RapidOCR call and are **deliberately untested**; the
claim above is scoped to the axes actually turned:

| knob | why no experiment |
|---|---|
| `Det.thresh` (pixel binarization) | Sits upstream of `box_thresh`, which was swept both ways (0.3 / 0.7): the loose side added 24 detected lines and changed no text, the tight side lost real lines. A pixel threshold that moved boxes would travel the same path, and the box-supply question is already answered. |
| `use_dilation` | Off in the production config; turning it on changes box growth, i.e. the same variable as `unclip_ratio`, which was swept (1.3 / 2.0, identical text). |
| `score_mode` (box score rule) | Only reorders or prunes boxes by confidence. `box_thresh` is the pruning dial and it was swept; at 0.3 the 24 extra lines changed no text, so a stricter score rule has nothing left to remove that matters. |
| `rec_batch_num` | Throughput only; it cannot move the text. It belongs to the perf work (`scripts/bench_extract.py`), not to accuracy. |

If one of these ever becomes relevant — a new page family, or a detector change —
it re-enters as a fresh sweep with the same harness, not as an assumption here.

## Second reads as a *gate*, not as better text

A second read buys 0.1 pp of accuracy, but it does distinguish right from wrong.
`ppv6_gate.py` measures the simplest version: same weights, same boxes, two
renders (2.0 and 2.5 px/pt), compare the two region texts. The foreign-architecture
variants and the cost ladder are in the next section.

| group | regions | share | wrong | error rate in group |
|---|---|---|---|---|
| reads agree | 104 | 81.9% | 29 | 27.9% |
| reads **disagree** | 23 | 18.1% | 20 | **87.0%** |

So a disagreement flags 18% of regions, of which 87% are genuinely wrong, at 3
false alarms out of 127 regions, and catches 41% (20/49) of all wrong regions.
`small` vs `medium` is a much worse gate at the same cost order (30 flagged, 66.7%
of them wrong, 10 false alarms), so the signal comes from the *pixels*, not from a
second model.

The blind spot is 29 regions where both reads agree and the text is still wrong.
No agreement test can see those; on a `Chemical Formula / Exact Mass` line the
printed mass can, which is exactly the referee already listed as priority 1.

Per document, the gate is cheap where the text is already good: CN119504738A
flags 5/39 regions (3 of them wrong, 0 false alarms), CN120118069A 3/34 (all 3
wrong), and the US patent 15/54 (14 wrong) — the last one mostly because its
native text layer is itself OCR output.

## A different-architecture model collaborates as a verifier, not as a reader

Measured 2026-11-16, same corpus, `ppv6_gate_arch.py` (region level, n=126) and
`ppv6_verifier.py` (line level, n=424). Every gate is scored the same way: what
share of regions it flags, how often a flagged region is really wrong
(precision), how much of all wrong regions it catches, and how many false alarms
it costs.

Region level, 126 regions / 48 wrong (production text vs the native layer):

| gate | flagged | precision | capture | false alarms | needs |
|---|---|---|---|---|---|
| scale 2.0 vs 2.5 (same model) | 18.3% | 87.0% | 41.7% | 3 | 2nd render pass |
| `small` vs `medium` | 23.0% | 65.5% | 39.6% | 10 | 2nd model pass |
| **`small` vs UniRec-0.1B** | 32.5% | **92.7%** | **79.2%** | **3** | 2nd, different-architecture engine |
| chemistry-vocabulary rule | 11.1% | **100%** | 29.2% | **0** | nothing |
| scale \| rule | 26.2% | 90.9% | 62.5% | 3 | 2nd render pass |
| scale \| UniRec | 35.7% | 86.7% | 81.2% | 6 | both |
| scale & UniRec | 15.1% | **100%** | 39.6% | **0** | both |

Line level, 424 lines / 288 wrong (the US patent's native layer is itself OCR
output, so this column is noisy — the Chinese-only split is beside it):

| gate | flagged | precision | capture | precision, Chinese only |
|---|---|---|---|---|
| RapidOCR's own score < 0.90 / 0.95 | 0.0% / 0.7% | n/a / 33.3% | 0.0% / 0.4% | n/a |
| RapidOCR's own score < 0.98 | 20.5% | 66.7% | 20.1% | 46.0% |
| vs Indra (detector + CJK CTC) | 43.2% | 58.5% | 37.1% | 34.6% |
| vs RepSVTR mobile (same family) | 37.0% | 71.3% | 38.9% | 44.7% |
| vs SVTRv2 server (same family) | 35.4% | 66.7% | 34.7% | 41.6% |
| any 2 of the 3 foreign reads | 36.3% | 66.9% | 35.8% | 41.8% |
| chemistry-vocabulary rule | 14.1% | **91.7%** | 19.1% | **78.3%** |
| rule \| RepSVTR | 43.9% | 75.8% | 49.0% | 46.2% |

What this says:

- A different architecture *does* add something — but only as a disagreement
  signal. UniRec's read is not better than production's: taking its text wherever
  the two differ drops region accuracy 98.62% → 98.11% (42 of 127 regions), and a
  perfect per-region mix would be worth only +0.17 pp (98.79%). Yet its errors land
  on different regions: flagging on disagreement catches 79% of every wrong region,
  against 42% for the free same-model gate, with the same 3 false alarms.
- The pattern is architecture-dependent, not "a second engine helps": a
  same-family CTC model (medium, RepSVTR, SVTRv2) is a much worse flagger
  (65–71% precision, 10–45 false alarms) because it fails on the same glyphs.
  UniRec is a seq2seq/VLM-style recognizer and Indra is a small script-routed CTC
  — Indra's flag is the worst of the three at line level (58.5%), so "different"
  alone is not the property that matters.
- At line level the deterministic chemistry-vocabulary rule beats every model on
  precision (91.7% / zero-cost, 5 false alarms in 424 lines) — it has nothing to
  catch when a line is wrong only in a digit or a hanzi, which is why its capture
  is 19%.
- Cost decides the tier. UniRec measured 329 ms per region (median, 152 regions)
  against 758 ms for a whole production page: a gate on every region is ~8× the
  page OCR cost and would dominate extraction. The free tier (a second render at
  2.5 px/pt, ~+100% page OCR time, plus the rule) reaches 62.5% capture at 90.9%
  precision; UniRec buys the last ~17 points of capture for an order of magnitude
  more compute.

So the answer to "can a small model of another architecture help" is: not by
reading, and not for free — but `small` vs UniRec at 92.7% precision / 79%
capture is the only second-engine signal in this whole study that is worth
considering, and it belongs in a review-triage path (or a sampled audit), not in
`raw_text` production.

## What this changes

- The earlier priority list said residual production errors are "mostly
  `accord-ing` artifacts". Measured on this corpus that is true only for the
  English patent: the 17 raw hyphen-looking matches in 126 regions are mostly
  legitimate hyphens (`LC-MS`, `PMG-53`, `Mrgpr-X`), and only 7 are real join
  stumps. Hyphen joining by layout block is therefore lower value than the
  referee and the gate, not the top item.
- Nothing in the pipeline changes on the strength of this section; it exists so
  the "just tune the OCR" question is answered with numbers.

Reproducing: `ppv6_sweep.py`, `ppv6_tta.py`, `ppv6_gate.py`, `ppv6_gate_arch.py`,
`ppv6_verifier.py`, `ppv6_gaps.py`, `ppv6_gate_docs.py` in `.tmp/ocrbench/`
(project venv; recognition-only paths set `Global.use_det` false, everything else
is the production wiring). Known smell: `ppv6_sweep.py` re-implements the
production page pass (`preprocess_img` → `detect_and_crop` → centre-in-box filter
→ `recognize_txt`) instead of calling it, so a change in `page_text` would not
reach the benchmark. If this becomes a permanent harness, extract the pass into
a parameterized function first.

## Recommendation and next steps

Terms used below: a **gate** is a rule or signal that decides whether a region's
text needs human review; **precision** is the share of flagged regions that are
really wrong; **coverage** is the share of all wrong regions a gate flags.
Precision buys trust in the flag, coverage decides how much silent error it
removes, and the flag rate is the human cost.

Three tiers, cheapest first:

1. **Free tier (build this first)** — second render at 2.5 px/pt plus the
   chemistry-vocabulary rule. Flags 26% of regions, 91% of them really wrong,
   catches 63% of all wrong regions, 3 false alarms in 126. Costs one extra page
   OCR pass (~+100% on 758 ms/page) and no new model.
2. **Intersection tier (shadow channel)** — free tier ∩ UniRec-0.1B disagreement.
   Flags 15% of regions at 100% precision with zero false alarms: a "certainly
   wrong, look here first" queue. Costs a UniRec pass (329 ms/region, ~8x page
   OCR), so it is worth running only on the free tier's output or on a sample.
3. **Full tier (do not build)** — UniRec on every region: 33% flagged, 93%
   precision, 79% coverage, but ~8x page OCR time. Only justifiable if OCR ever
   becomes an online service.

Before the thresholds above are trusted in production, the evaluation set has to
grow: 126 regions and 424 lines put the confidence interval around "3 false
alarms" wider than the difference between the tiers. The measurement harness
reproduces the extraction corpus flexibly enough to extend it to every page of the
library that has a text layer.

Detector parameter sweeping is closed: 13 variants (box_thresh, unclip_ratio,
thresh, limit_side_len, limit_type, use_dilation, score_mode, recognition input
height, line assignment) are all within ±0.05 pp of the baseline or worse, so no
further sweep is worth running.
