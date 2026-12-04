"""Page-level gold workbench: add missing pairs and link structures.

This is a separate UI from ``annotate.py``. The candidate form is useful for
reviewing silver rows; this workbench is page-oriented:

* every evidence box on the page can become an anchor or a measurement cell;
* every detected structure in the document can be linked to a pair;
* a missing pair can be created without a silver candidate;
* the page can be marked exhaustive only after its gaps are added.

The page image is the source of truth. Nothing is written to the committed gold
file until ``--export`` (or adjudication) runs.

Usage::

    uv run python tests/gold/page_annotate.py \
        --candidates .tmp/gold-silver.jsonl \
        --annotator C --work-dir .tmp/gold-pages
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
import webbrowser
from datetime import date
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
DEFAULT_MANIFEST = HERE / "manifest.json"
DEFAULT_CANDIDATES = Path(".tmp/gold-silver.jsonl")
DEFAULT_WORK_DIR = Path(".tmp/gold-pages")

try:
    from .annotate import (
        _load_jsonl,
        _make_gold,
        _manifest_doc,
        _page_meta,
        _page_png,
        _pdf_path,
        _save_state,
        _state_path,
        _text,
    )
    from .validate import load_manifest
except ImportError:  # pragma: no cover - direct script execution
    from annotate import (
        _load_jsonl,
        _make_gold,
        _manifest_doc,
        _page_meta,
        _page_png,
        _pdf_path,
        _save_state,
        _state_path,
        _text,
    )
    from validate import load_manifest


def _configure_repositories() -> None:
    from mbforge.db.sqlite.repositories import create_repositories
    from mbforge.service.ports import configure_repository_factory

    configure_repository_factory(create_repositories)


def _page_key(doc_id: str, page: int) -> str:
    return f"{doc_id}:{page}"


def _load_page_state(path: Path, annotator: str) -> dict[str, Any]:
    if not path.is_file():
        return {
            "annotator": annotator,
            "decisions": {},
            "manual": {},
            "pages": {},
        }
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SystemExit(f"{path}: invalid page annotation state")
    data.setdefault("annotator", annotator)
    data.setdefault("decisions", {})
    data.setdefault("manual", {})
    data.setdefault("pages", {})
    return data


def _candidate_page(candidate: dict[str, Any]) -> int | None:
    page = (candidate.get("anchor") or {}).get("page")
    return page if isinstance(page, int) else None


def _pair_doc(candidate: dict[str, Any]) -> str:
    return str((candidate.get("doc") or {}).get("doc_id") or "")


def _bbox(values: Any) -> list[float] | None:
    if isinstance(values, dict):
        keys = ("x0", "y0", "x1", "y1")
        if all(key in values for key in keys):
            return [float(values[key]) for key in keys]
        return None
    if isinstance(values, (list, tuple)) and len(values) == 4:
        return [float(value) for value in values]
    return None


def _evidence_item(row: Any) -> dict[str, Any]:
    return {
        "id": row.evidence_id,
        "kind": row.kind,
        "page": row.page,
        "bbox": list(row.bbox),
        "text": _text(row.raw_text)[:400],
    }


def _structure_item(
    row: dict[str, Any],
    molecule: dict[str, Any] | None,
    evidence: Any | None,
) -> dict[str, Any] | None:
    bbox = _bbox(
        {
            "x0": row.get("bbox_x0"),
            "y0": row.get("bbox_y0"),
            "x1": row.get("bbox_x1"),
            "y1": row.get("bbox_y1"),
        }
    )
    if not bbox:
        return None
    molecule = molecule or {}
    smiles = str(
        molecule.get("canonical_smiles")
        or molecule.get("smiles")
        or row.get("vlm_verified_esmiles")
        or ""
    ).strip()
    if not smiles:
        return None
    evidence_id = row.get("evidence_id") or (
        evidence.evidence_id if evidence is not None else ""
    )
    page = int(row.get("page") or 0) + 1
    return {
        "mol_id": str(row.get("mol_id") or ""),
        "page": page,
        "bbox": bbox,
        "evidence_id": evidence_id,
        "smiles": smiles,
        "esmiles": str(molecule.get("esmiles") or ""),
        "name": str(molecule.get("name") or ""),
        "context": _text(row.get("context_text"))[:300],
        "crop_url": (
            f"/api/crop?doc={row.get('doc_id')}&name={Path(row['crop_relpath']).name}"
            if row.get("crop_relpath")
            else None
        ),
    }


def _manual_candidate(
    doc: dict[str, Any], page: int, page_width: float | None = None
) -> dict[str, Any]:
    identifier = f"manual:{doc['doc_id']}:{page}:{uuid.uuid4().hex[:8]}"
    return {
        "prediction_id": identifier,
        "doc": doc,
        "anchor": {
            "kind": "table_cell",
            "key_space": "compound",
            "label_raw": "",
            "label_key": "",
            "page": page,
            "bbox": [],
            "evidence_id": "",
        },
        "subject": None,
        "relation_type": "measured_as",
        "measurement": {
            "measurement_id": f"manual-{uuid.uuid4().hex[:8]}",
            "metric": "",
            "measurement_kind": "quantitative",
            "value": {"raw_text": ""},
            "cell": {"page": page},
            "evidence_ids": [],
        },
        "page_width": page_width,
    }


class PageApp:
    def __init__(
        self,
        *,
        candidates: list[dict[str, Any]],
        manifest_path: Path,
        library_root: Path,
        work_dir: Path,
        annotator: str,
    ) -> None:
        self.silver = candidates
        self.docs = load_manifest(manifest_path)
        self.library_root = library_root
        self.annotator = annotator
        self.state_path = _state_path(work_dir, annotator)
        self.state = _load_page_state(self.state_path, annotator)
        self._evidence_cache: dict[str, list[Any]] = {}
        self._structure_cache: dict[str, list[dict[str, Any]]] = {}
        self._pdf_cache: dict[str, Path] = {}

    # ── candidate/state helpers ─────────────────────────────────

    def _all_candidates(self) -> list[dict[str, Any]]:
        manual = list(self.state["manual"].values())
        return [*self.silver, *manual]

    def _by_id(self, prediction_id: str) -> dict[str, Any] | None:
        return next(
            (
                candidate
                for candidate in self._all_candidates()
                if str(candidate.get("prediction_id")) == prediction_id
            ),
            None,
        )

    def _decision(self, prediction_id: str) -> dict[str, Any]:
        return self.state["decisions"].get(prediction_id) or {"status": "pending"}

    def _pdf(self, candidate: dict[str, Any]) -> Path:
        doc_id = _pair_doc(candidate)
        if doc_id not in self._pdf_cache:
            self._pdf_cache[doc_id] = _pdf_path(self.library_root, candidate)
        return self._pdf_cache[doc_id]

    def _evidence(self, doc_id: str) -> list[Any]:
        if doc_id not in self._evidence_cache:
            from mbforge.service.pipeline.artifacts.evidence_join import (
                load_document_evidence,
            )

            self._evidence_cache[doc_id] = load_document_evidence(
                self.library_root, doc_id
            )
        return self._evidence_cache[doc_id]

    def _find_structure_evidence(
        self, doc_id: str, bbox: list[float], page: int
    ) -> Any | None:
        best = None
        best_iou = 0.0
        for row in self._evidence(doc_id):
            if row.page != page:
                continue
            candidate_bbox = list(row.bbox)
            x0 = max(candidate_bbox[0], bbox[0])
            y0 = max(candidate_bbox[1], bbox[1])
            x1 = min(candidate_bbox[2], bbox[2])
            y1 = min(candidate_bbox[3], bbox[3])
            intersection = max(0.0, x1 - x0) * max(0.0, y1 - y0)
            union = (
                (candidate_bbox[2] - candidate_bbox[0])
                * (candidate_bbox[3] - candidate_bbox[1])
                + (bbox[2] - bbox[0]) * (bbox[3] - bbox[1])
                - intersection
            )
            iou = intersection / union if union else 0.0
            if iou > best_iou:
                best, best_iou = row, iou
        return best if best_iou >= 0.3 else None

    def _structures(self, doc_id: str) -> list[dict[str, Any]]:
        if doc_id in self._structure_cache:
            return self._structure_cache[doc_id]
        from mbforge.db.detection_store import load_detections
        from mbforge.service.use_cases.molecule.queries import get_molecule

        rows = load_detections(self.library_root, doc_id)
        structures: list[dict[str, Any]] = []
        for row in rows:
            mol_id = str(row.get("mol_id") or "")
            molecule = None
            if mol_id:
                try:
                    molecule = get_molecule(str(self.library_root), mol_id)
                except Exception:  # noqa: BLE001 - a missing row is not fatal
                    molecule = None
            evidence = None
            bbox = _bbox(
                {
                    "x0": row.get("bbox_x0"),
                    "y0": row.get("bbox_y0"),
                    "x1": row.get("bbox_x1"),
                    "y1": row.get("bbox_y1"),
                }
            )
            if row.get("evidence_id"):
                evidence = next(
                    (
                        item
                        for item in self._evidence(doc_id)
                        if item.evidence_id == row["evidence_id"]
                    ),
                    None,
                )
            elif bbox:
                evidence = self._find_structure_evidence(
                    doc_id, bbox, int(row.get("page") or 0) + 1
                )
            item = _structure_item(row, molecule, evidence)
            if item is not None:
                structures.append(item)
        structures.sort(
            key=lambda item: (item["page"], item["bbox"][1], item["bbox"][0])
        )
        self._structure_cache[doc_id] = structures
        return structures

    def structures(
        self,
        doc_id: str,
        *,
        query: str = "",
        page: int | None = None,
        near_page: int | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Search document detections without forcing the current page."""
        items = list(self._structures(doc_id))
        if page is not None:
            items = [item for item in items if item["page"] == page]
        needle = query.strip().casefold()
        if needle:
            items = [
                item
                for item in items
                if needle
                in " ".join(
                    str(item.get(field) or "")
                    for field in (
                        "page",
                        "name",
                        "mol_id",
                        "smiles",
                        "esmiles",
                        "context",
                    )
                ).casefold()
                or needle == f"p{item.get('page')}"
            ]
        if near_page is not None:
            items.sort(
                key=lambda item: (
                    0 if item.get("page") == near_page else 1,
                    abs(int(item.get("page") or 0) - near_page),
                    item.get("page") or 0,
                    item["bbox"][1],
                )
            )
        total = len(items)
        limit = max(1, min(limit, 200))
        offset = max(0, offset)
        return {"total": total, "items": items[offset : offset + limit]}

    def pages(self) -> dict[str, Any]:
        pages: dict[tuple[str, int], dict[str, Any]] = {}
        for candidate in self._all_candidates():
            doc_id = _pair_doc(candidate)
            page = _candidate_page(candidate)
            if not doc_id or page is None:
                continue
            key = _page_key(doc_id, page)
            entry = pages.setdefault(
                key,
                {
                    "doc_id": doc_id,
                    "page": page,
                    "page_annotation": self.state["pages"].get(key, "targeted"),
                    "pending": 0,
                    "total": 0,
                },
            )
            entry["total"] += 1
            if self._decision(str(candidate.get("prediction_id"))).get("status") == (
                "pending"
            ):
                entry["pending"] += 1
        return {
            "annotator": self.annotator,
            "pages": sorted(
                pages.values(), key=lambda item: (item["doc_id"], item["page"])
            ),
        }

    def page_data(self, doc_id: str, page: int) -> dict[str, Any]:
        candidates = [
            candidate
            for candidate in self._all_candidates()
            if _pair_doc(candidate) == doc_id and _candidate_page(candidate) == page
        ]
        if not candidates:
            raise ValueError("no candidates on that page")
        first = candidates[0]
        pdf = self._pdf(first)
        width, height = _page_meta(str(pdf), page)
        evidence = [
            _evidence_item(row) for row in self._evidence(doc_id) if row.page == page
        ]
        return {
            "doc_id": doc_id,
            "page": page,
            "page_width": width,
            "page_height": height,
            "page_annotation": self.state["pages"].get(
                _page_key(doc_id, page), "targeted"
            ),
            "manifest_doc": _manifest_doc(first, self.docs),
            "pairs": [
                {
                    "candidate": candidate,
                    "decision": self._decision(str(candidate.get("prediction_id"))),
                }
                for candidate in candidates
            ],
            "evidence": evidence,
            "structure_total": len(self._structures(doc_id)),
        }

    def save_pair(self, payload: dict[str, Any]) -> dict[str, Any]:
        prediction_id = str(payload.get("prediction_id") or "")
        candidate = self._by_id(prediction_id)
        if candidate is None:
            raise ValueError("unknown pair")
        status = str(payload.get("status") or "pending")
        if status not in {"pending", "accepted", "absent", "insufficient", "skipped"}:
            raise ValueError("unknown decision status")
        page = _candidate_page(candidate)
        if page is None:
            raise ValueError("pair has no page")
        page_annotation = str(payload.get("page_annotation") or "targeted")
        if page_annotation not in {"exhaustive", "targeted"}:
            raise ValueError("invalid page annotation")
        self.state["pages"][_page_key(_pair_doc(candidate), page)] = page_annotation
        decision: dict[str, Any] = {
            "status": status,
            "page_annotation": page_annotation,
            "edits": payload.get("edits") or {},
            "notes": _text(payload.get("notes")),
            "updated": date.today().isoformat(),
        }
        if status in {"accepted", "absent", "insufficient"}:
            decision["gold"] = _make_gold(
                candidate, decision, self.docs, annotator=self.annotator
            )
        self.state["decisions"][prediction_id] = decision
        _save_state(self.state_path, self.state)
        return decision

    def set_page_annotation(self, doc_id: str, page: int, value: str) -> None:
        if value not in {"exhaustive", "targeted"}:
            raise ValueError("invalid page annotation")
        self.state["pages"][_page_key(doc_id, page)] = value
        _save_state(self.state_path, self.state)

    def add_manual(self, doc_id: str, page: int) -> dict[str, Any]:
        source = next(
            (candidate for candidate in self.silver if _pair_doc(candidate) == doc_id),
            None,
        )
        if source is None:
            raise ValueError("unknown document")
        candidate = _manual_candidate(source.get("doc") or {}, page)
        self.state["manual"][candidate["prediction_id"]] = candidate
        self.state["pages"].setdefault(_page_key(doc_id, page), "targeted")
        _save_state(self.state_path, self.state)
        return candidate


def _html() -> str:
    return """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>MBForge page workbench</title>
<style>
:root { color-scheme:light dark; --bg:#fafafa; --fg:#111; --muted:#666;
--border:#d0d0d0; --surface:#fff; --accent:#0b6bcb; --ok:#16794b;
--warn:#a65b00; --err:#b42318; --select:#d4a017; }
@media (prefers-color-scheme:dark){:root{--bg:#111;--fg:#eee;--muted:#aaa;
--border:#444;--surface:#1b1b1b;--accent:#6aa9ff;--ok:#58d68d;--warn:#f5b041;
--err:#ff7b72;--select:#f1c40f}}
*{box-sizing:border-box} body{margin:0;font:13px/1.35 system-ui,sans-serif;
background:var(--bg);color:var(--fg)} header{display:flex;gap:12px;align-items:center;
padding:9px 14px;border-bottom:1px solid var(--border);background:var(--surface)}
header h1{font-size:15px;margin:0}.spacer{margin-left:auto}
main{display:grid;grid-template-columns:minmax(0,1fr) 470px;height:calc(100vh - 48px)}
#viewer{overflow:auto;padding:12px;background:#777}
#stage{position:relative;width:fit-content;margin:auto}#page{display:block;max-width:100%}
#page.drawing{cursor:crosshair;user-select:none}
.overlay{position:absolute;border:2px solid var(--accent);background:transparent;pointer-events:none}
.overlay.ghost{border-width:1px;opacity:.35}.overlay.ghost span{display:none}
.overlay.structure{border-color:var(--ok)}
.overlay.evidence{border-color:var(--select);background:
color-mix(in srgb,var(--select) 15%,transparent)}
.overlay.ghost{border-color:var(--muted)!important}
.overlay span{position:absolute;left:0;top:-18px;padding:0 3px;background:var(--surface);
color:var(--fg);font-size:10px;white-space:nowrap}
#panel{overflow:auto;padding:12px;border-left:1px solid var(--border);background:var(--surface)}
h2{font-size:13px;margin:12px 0 6px;color:var(--muted);text-transform:uppercase}
h3{font-size:14px;margin:0 0 4px}.row{display:grid;grid-template-columns:105px 1fr;
gap:6px;margin:4px 0;align-items:start}.row label{color:var(--muted)}
input,select,textarea{width:100%;padding:4px 6px;border:1px solid var(--border);
border-radius:4px;background:var(--bg);color:var(--fg);font:inherit}
textarea{min-height:50px}.bbox{display:grid;grid-template-columns:repeat(4,1fr);gap:3px}
button{padding:5px 8px;border:1px solid var(--border);border-radius:4px;
background:var(--bg);color:var(--fg);cursor:pointer}button.primary{background:var(--accent);
border-color:var(--accent);color:white}button.ok{border-color:var(--ok)}
button.warn{border-color:var(--warn)}.card{border:1px solid var(--border);
border-radius:5px;padding:5px 7px;margin:5px 0;background:var(--bg)}
.card button{float:right}.muted{color:var(--muted)}.message{min-height:18px;margin-top:6px}
.message.error{color:var(--err)}.message.ok{color:var(--ok)}
.crop{max-height:80px;max-width:100%;display:block;margin:3px 0;background:white}
.actions{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
select{max-width:100%}
.help{border:1px solid var(--border);border-radius:5px;padding:7px 9px;margin-bottom:10px;
background:var(--bg);font-size:12px}.help summary{cursor:pointer;font-weight:600}
.help ol{margin:5px 0 5px 18px;padding:0}.help li{margin:2px 0}
.swatch{display:inline-block;width:12px;height:12px;border:2px solid var(--accent);
vertical-align:-2px;margin:0 3px}.swatch.structure{border-color:var(--ok)}
.swatch.evidence{border-color:var(--select)}.swatch.ghost{border-color:var(--muted);opacity:.45}
#page.drawing{cursor:crosshair;user-select:none}
</style></head>
<body>
<header><h1>Page workbench</h1><span id="annotator" class="muted"></span>
<select id="pages"></select><span class="spacer"></span><span id="counts" class="muted"></span></header>
<main><section id="viewer"><div id="stage"><img id="page" alt="page"></div></section>
<aside id="panel">
  <details class="help" open>
    <summary>How to use / legend</summary>
    <ol>
      <li>Pick a page in the top dropdown.</li>
      <li>Click <b>open</b> on a pair below.</li>
      <li>Click <b>Draw anchor</b>, then drag over the compound label/row.</li>
      <li>Find the structure below and click <b>Link</b>; use <b>Draw structure</b> if its box is wrong.</li>
      <li>Check metric/raw value/unit, then click <b>Accept</b>.</li>
    </ol>
    <p><span class="swatch"></span>blue = selected anchor &nbsp;
      <span class="swatch structure"></span>green = selected structure &nbsp;
      <span class="swatch evidence"></span>orange = selected evidence</p>
    <p><span class="swatch ghost"></span>thin gray = all candidates (optional checkbox).
      <b>Use anchor/value</b> copies an evidence bbox; <b>New missing pair</b> adds a pair
      the pipeline missed.</p>
  </details>
  <div class="row"><label>page annotation</label>
    <select id="page_annotation"><option value="targeted">targeted</option>
      <option value="exhaustive">exhaustive</option></select></div>
  <div class="row"><label>overlays</label><label class="muted">
    <input id="show_all" type="checkbox" style="width:auto"> all candidate boxes</label></div>
  <div class="actions"><button class="primary" id="add" title="Create a pair the silver candidates missed">New missing pair</button>
    <button id="draw_anchor" title="Drag on the page to set the anchor bbox">Draw anchor</button>
    <button id="draw_structure" title="Drag on the page to set the structure bbox">Draw structure</button></div>
  <h2>Pairs on page</h2><div id="pairs"></div>
  <h2>Selected pair</h2><div id="editor"><p class="muted">Select a pair.</p></div>
  <div class="row"><label>notes</label><textarea id="notes"></textarea></div>
  <div class="actions"><button class="primary" id="accept">Accept</button>
    <button class="warn" id="insufficient">Insufficient</button>
    <button class="warn" id="absent">Absent</button>
    <button id="skip">Skip</button></div>
  <div id="message" class="message"></div>
  <h2>Evidence on page → anchor/value</h2><div id="evidence"></div>
  <h2>Structures in document → link</h2>
  <div class="row"><label>search</label><input id="structure_search" placeholder="page, name, or SMILES"></div>
  <div class="row"><label>found</label><span id="structure_count" class="muted"></span></div>
  <div id="structures"></div>
  <div class="actions"><button id="structure_more">More structures</button></div>
</aside></main>
<script>
const annotator = new URLSearchParams(location.search).get("annotator") || "C";
let pages = [], data = null, selected = null;
let selectedAnchor = null, selectedValue = null, selectedStructure = null;
let drawing = null, drawStart = null;
let structureItems = [], structureTotal = 0, structureOffset = 0, structureTimer = null;
const $ = id => document.getElementById(id);
const esc = v => String(v ?? "").replaceAll("&","&amp;").replaceAll('"',"&quot;")
  .replaceAll("<","&lt;").replaceAll(">","&gt;");
const num = id => $(id).value === "" ? null : Number($(id).value);
const val = id => $(id).value;
function field(label,id,value,type="text"){return `<div class="row"><label>${label}</label>
  <input id="${id}" type="${type}" value="${esc(value)}"></div>`;}
function bboxFields(prefix,box){const v=Array.isArray(box)?box:["","","",""];
  return `<div class="row"><label>bbox</label><div class="bbox">${["x0","y0","x1","y1"]
    .map((n,i)=>`<input id="${prefix}_${n}" type="number" step="0.01" value="${v[i]}" aria-label="${prefix} ${n}">`).join("")}</div></div>`;}
function msg(text,kind=""){ $("message").textContent=text; $("message").className=`message ${kind}`; }
function setImage(){
  if(!data) return; const img=$("page");
  img.onload=()=>draw(); img.src=`/api/page?doc=${encodeURIComponent(data.doc_id)}&page=${data.page}`;
  requestAnimationFrame(draw); img.decode?.().then(draw).catch(()=>{});
}
function draw(){
  if(!data) return; const stage=$("stage"), img=$("page");
  if(!img.clientWidth||!data.page_width) return;
  stage.style.width=`${img.clientWidth}px`; stage.style.height=`${img.clientHeight}px`;
  stage.querySelectorAll(".overlay").forEach(n=>n.remove());
  const add=(box,cls,label)=>{if(!Array.isArray(box)||box.length!==4) return;
    const [x0,y0,x1,y1]=box; const n=document.createElement("div");
    n.className=`overlay ${cls}`; n.style.left=`${x0/data.page_width*100}%`;
    n.style.top=`${(data.page_height-y1)/data.page_height*100}%`;
    n.style.width=`${(x1-x0)/data.page_width*100}%`;
    n.style.height=`${(y1-y0)/data.page_height*100}%`;
    const s=document.createElement("span"); s.textContent=label; n.appendChild(s);
    stage.appendChild(n);};
  const showAll=$("show_all")?.checked;
  const bboxFromForm=(prefix,fallback)=>{
    if(!$(`${prefix}_x0`)) return fallback;
    const values=["x0","y0","x1","y1"].map(n=>num(`${prefix}_${n}`));
    return values.every(v=>v!==null) ? values : fallback;
  };
  for(const pair of data.pairs){
    const id=pair.candidate.prediction_id;
    if(!showAll && id!==selected) continue;
    const selectedPair=id===selected;
    const c=pair.candidate, e=pair.decision.edits||{};
    const anchor={...(c.anchor||{}),...(e.anchor||{})};
    const subject={...(c.subject||{}),...(e.subject||{})};
    const anchorBox=selectedPair?bboxFromForm("anchor",anchor.bbox):anchor.bbox;
    const subjectBox=selectedPair?bboxFromForm("subject",subject.bbox):subject.bbox;
    add(anchorBox, selectedPair?"":"ghost", selectedPair?`anchor ${anchor.label_raw||""}`:"");
    if(c.subject||e.subject) add(subjectBox, selectedPair?"structure":"structure ghost", selectedPair?"structure":"");
  }
  if(selectedAnchor) add(selectedAnchor.bbox,"evidence","anchor evidence");
  if(selectedValue) add(selectedValue.bbox,"evidence","value evidence");
}
function render(){
  if(!data) return;
  renderPairs(); renderEditor(); renderEvidence(); renderStructures(); draw();
}
function pairLabel(pair){
  const c=pair.candidate, d=pair.decision||{};
  return `${(c.anchor||{}).label_raw||c.prediction_id} · ${d.status||"pending"}`;
}
function renderPairs(){
  $("pairs").innerHTML=data.pairs.map(pair=>`<div class="card">
    <button data-id="${esc(pair.candidate.prediction_id)}" title="Select this pair for editing">open</button>
    <b>${esc(pairLabel(pair))}</b><br><span class="muted">${esc(pair.candidate.measurement?.metric||"")}
    ${esc(pair.candidate.measurement?.value?.raw_text||"")}</span></div>`).join("");
  $("pairs").querySelectorAll("button").forEach(b=>b.onclick=()=>{
    selected=b.dataset.id; selectedAnchor=selectedValue=selectedStructure=null; render();});
}
function renderEditor(){
  const pair=data.pairs.find(p=>p.candidate.prediction_id===selected);
  if(!pair){$("editor").innerHTML='<p class="muted">Select a pair.</p>';return;}
  const c=pair.candidate, e=pair.decision.edits||{}, a={...(c.anchor||{}),...(e.anchor||{})};
  const s={...(c.subject||{}),...(e.subject||{})}; const m={...(c.measurement||{}),...(e.measurement||{})};
  const v={...((c.measurement||{}).value||{}),...(m.value||{})};
  $("editor").innerHTML=`<h3>${esc(c.prediction_id)}</h3>`+
    field("label raw","label_raw",a.label_raw)+field("label key","label_key",a.label_key)+
    bboxFields("anchor",a.bbox)+field("SMILES","smiles",s.smiles)+
    field("E-SMILES","esmiles",s.esmiles)+
    `<div class="row"><label>identity</label><select id="identity_level">${["connectivity","exact_stereo","exact_isotopes","parent_after_desalting","tautomer_collapsed"].map(v=>`<option value="${v}" ${v===(s.identity_level||"connectivity")?"selected":""}>${v}</option>`).join("")}</select></div>`+
    bboxFields("subject",s.bbox)+
    field("metric","metric",m.metric)+field("raw value","raw_text",v.raw_text)+
    field("operator","operator",v.operator)+field("canonical value","canonical_value",v.canonical_value,"number")+
    field("canonical unit","canonical_unit",v.canonical_unit)+
    field("assay target","assay_target",m.assay?.target||"")+
    `<p class="muted">anchor ev: ${esc(a.evidence_id||"—")} · structure p${esc(s.page||"—")} ev: ${esc(s.evidence_id||"—")} `+
    `· value ev: ${esc((m.evidence_ids||[]).join(",")||"—")}</p>`;
  $("page_annotation").value=data.page_annotation;
  $("notes").value=pair.decision.notes||"";
  const status=pair.decision.status||"pending";
  msg(status==="pending"?"":`saved: ${status}`);
}
function renderEvidence(){
  $("evidence").innerHTML=(data.evidence||[]).map((ev,i)=>`<div class="card">
    <button data-kind="anchor" data-i="${i}" title="Copy this evidence bbox to the anchor">Use anchor</button>
    <button data-kind="value" data-i="${i}" title="Copy this evidence bbox to the measurement">Use value</button>
    <b>${esc(ev.kind)}</b> <span class="muted">p${ev.page} [${ev.bbox.map(x=>x.toFixed(1)).join(", ")}]</span>
    <div class="muted">${esc(ev.text||"")}</div></div>`).join("");
  $("evidence").querySelectorAll("button").forEach(b=>b.onclick=()=>useEvidence(b.dataset.kind,data.evidence[+b.dataset.i]));
}
function useEvidence(kind,ev){
  if(kind==="anchor"){
    selectedAnchor=ev;
    if($("anchor_x0")){const b=ev.bbox; $("anchor_x0").value=b[0];$("anchor_y0").value=b[1];$("anchor_x1").value=b[2];$("anchor_y1").value=b[3];}
    msg(`anchor bbox set from ${ev.id.slice(0,8)}; enter label text`,"ok");
  }else{
    selectedValue=ev;
    msg(`value evidence ${ev.id.slice(0,8)} selected; fill metric/value`,"ok");
  }
  draw();
}
function pagePoint(event){
  const img=$("page"), rect=img.getBoundingClientRect();
  const x=(event.clientX-rect.left)/rect.width*data.page_width;
  const y=data.page_height-(event.clientY-rect.top)/rect.height*data.page_height;
  return [Math.max(0,Math.min(data.page_width,x)), Math.max(0,Math.min(data.page_height,y))];
}
function startDrawing(kind){
  if(!selected){msg("select a pair first","error");return;}
  drawing=kind; drawStart=null; $("page").classList.add("drawing");
  msg(kind==="anchor"?"drag over the anchor on the page":"drag over the structure on the page","ok");
}
function finishDrawing(event){
  if(!drawing||!drawStart) return;
  const end=pagePoint(event), start=drawStart;
  const box=[Math.min(start[0],end[0]),Math.min(start[1],end[1]),
    Math.max(start[0],end[0]),Math.max(start[1],end[1])];
  const prefix=drawing;
  for(const [name,value] of [["x0",box[0]],["y0",box[1]],["x1",box[2]],["y1",box[3]]]){
    const input=$(prefix+"_"+name); if(input) input.value=value.toFixed(2);
  }
  drawing=null; drawStart=null; $("page").classList.remove("drawing"); draw();
  msg("bbox updated; review it, then Accept","ok");
}
function renderStructures(){
  $("structure_count").textContent=`${structureItems.length} of ${structureTotal}`;
  $("structures").innerHTML=structureItems.map((s,i)=>`<div class="card">
    <button data-i="${i}" title="Link this structure to the selected pair">Link</button><b>p${s.page}</b> ${esc(s.name||s.mol_id||"")}
    <div class="muted">${esc(s.smiles)}</div>
    ${s.crop_url?`<img class="crop" src="${esc(s.crop_url)}" alt="structure crop">`:""}
    ${s.evidence_id?"":"<div class='muted'>no evidence id — link will be rejected</div>"}
  </div>`).join("") || '<p class="muted">No structures match.</p>';
  $("structures").querySelectorAll("button").forEach(b=>b.onclick=()=>linkStructure(structureItems[+b.dataset.i]));
  $("structure_more").style.display=structureItems.length<structureTotal?"inline-block":"none";
}
async function loadStructures(reset){
  if(!data) return;
  if(reset){structureItems=[];structureOffset=0;structureTotal=0;}
  const q=encodeURIComponent($("structure_search").value.trim());
  const url=`/api/structures?doc=${encodeURIComponent(data.doc_id)}&q=${q}`+
    `&near_page=${data.page}&limit=50&offset=${structureOffset}`;
  try{
    const response=await fetch(url); const result=await response.json();
    if(!response.ok) throw new Error(result.error||"structure search failed");
    structureItems=reset?result.items:[...structureItems,...result.items];
    structureTotal=result.total; structureOffset=structureItems.length;
    renderStructures();
  }catch(error){msg(error.message,"error");}
}
function linkStructure(s){
  if(!selected){msg("select a pair first","error");return;}
  selectedStructure=s;
  if($("smiles")){$("smiles").value=s.smiles; $("esmiles").value=s.esmiles||s.smiles;
    if($("subject_x0")){const b=s.bbox;$("subject_x0").value=b[0];$("subject_y0").value=b[1];$("subject_x1").value=b[2];$("subject_y1").value=b[3];}}
  msg(`structure p${s.page} ${s.evidence_id?"linked":"selected (no evidence)"}`,"ok"); draw();
}
function collect(){
  const pair=data.pairs.find(p=>p.candidate.prediction_id===selected);
  const current=pair?.candidate||{}; const decision=pair?.decision?.edits||{};
  const anchorCurrent={...(current.anchor||{}),...(decision.anchor||{})};
  const subjectCurrent={...(current.subject||{}),...(decision.subject||{})};
  const measurementCurrent={...(current.measurement||{}),...(decision.measurement||{})};
  return {
    anchor:{label_raw:val("label_raw"),label_key:val("label_key"),
      bbox:["x0","y0","x1","y1"].map(n=>num(`anchor_${n}`)),
      evidence_id:selectedAnchor?.id || anchorCurrent.evidence_id || ""},
    subject:{kind:"molecule",smiles:val("smiles"),esmiles:val("esmiles"),
      identity_level:val("identity_level"),page:selectedStructure?.page || subjectCurrent.page || data.page,
      bbox:["x0","y0","x1","y1"].map(n=>num(`subject_${n}`)),
      evidence_id:selectedStructure?.evidence_id || subjectCurrent.evidence_id || ""},
    measurement:{metric:val("metric"),measurement_kind:"quantitative",
      value:{raw_text:val("raw_text"),operator:val("operator"),
        canonical_value:num("canonical_value"),canonical_unit:val("canonical_unit")},
      cell:{page:data.page},
      evidence_ids:selectedValue?.id?[selectedValue.id]:(measurementCurrent.evidence_ids||[]),
      assay:{target:val("assay_target")}}
  };
}
async function save(status){
  if(!selected) return;
  const body={annotator,prediction_id:selected,status,
    page_annotation:$("page_annotation").value,edits:collect(),notes:$("notes").value};
  try{
    const response=await fetch("/api/pair-decision",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    const result=await response.json(); if(!response.ok) throw new Error(result.error||"save failed");
    msg(`saved: ${status}`,"ok"); await loadPage(data.doc_id,data.page);
  }catch(error){msg(error.message,"error");}
}
async function addPair(){
  try{
    const response=await fetch("/api/manual-pair",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({doc_id:data.doc_id,page:data.page})});
    const result=await response.json(); if(!response.ok) throw new Error(result.error||"add failed");
    selected=result.candidate.prediction_id; await loadPage(data.doc_id,data.page);
  }catch(error){msg(error.message,"error");}
}
async function loadPage(doc,page){
  const response=await fetch(`/api/page-data?doc=${encodeURIComponent(doc)}&page=${page}`);
  const result=await response.json(); if(!response.ok) throw new Error(result.error||"load failed");
  data=result; selected=data.pairs.some(p=>p.candidate.prediction_id===selected)?selected:data.pairs[0]?.candidate.prediction_id;
  selectedAnchor=selectedValue=selectedStructure=null;
  $("annotator").textContent=`annotator ${annotator}`;
  $("page_annotation").value=data.page_annotation;
  renderPairs(); renderEditor(); renderEvidence(); setImage();
  $("structure_search").value=""; structureItems=[]; structureTotal=0; structureOffset=0;
  loadStructures(true).then(renderStructures);
  const done=data.pairs.filter(p=>(p.decision.status||"pending")!=="pending").length;
  $("counts").textContent=`${done}/${data.pairs.length} decided`;
}
async function loadPages(){
  const result=await (await fetch("/api/pages")).json();
  pages=result.pages; $("pages").innerHTML=pages.map(p=>`<option value="${p.doc_id}:${p.page}">
    ${p.doc_id} p${p.page} (${p.pending} pending / ${p.total})</option>`).join("");
  if(!pages.length){msg("no pages","error");return;}
  const first=pages.find(p=>p.pending>0)||pages[0]; $("pages").value=`${first.doc_id}:${first.page}`;
  await loadPage(first.doc_id,first.page);
}
$("pages").onchange=()=>{const [doc,page]=$("pages").value.split(":");loadPage(doc,+page).catch(e=>msg(e.message,"error"));};
$("page_annotation").onchange=async()=>{try{const r=await fetch("/api/page-annotation",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({doc_id:data.doc_id,page:data.page,value:$("page_annotation").value})});const j=await r.json();if(!r.ok)throw new Error(j.error);data.page_annotation=$("page_annotation").value;msg("page annotation saved","ok");}catch(e){msg(e.message,"error");}};
$("accept").onclick=()=>save("accepted"); $("absent").onclick=()=>save("absent");
$("insufficient").onclick=()=>save("insufficient"); $("skip").onclick=()=>save("skipped");
$("add").onclick=addPair;
$("draw_anchor").onclick=()=>startDrawing("anchor");
$("draw_structure").onclick=()=>startDrawing("subject");
$("structure_search").oninput=()=>{clearTimeout(structureTimer);structureTimer=setTimeout(()=>loadStructures(true),250);};
$("structure_more").onclick=()=>loadStructures(false);
$("page").addEventListener("mousedown",event=>{if(!drawing)return;event.preventDefault();drawStart=pagePoint(event);});
window.addEventListener("mousemove",event=>{if(!drawing||!drawStart)return;event.preventDefault();});
window.addEventListener("mouseup",finishDrawing);
$("show_all").onchange=draw;
loadPages().catch(e=>msg(e.message,"error"));
</script>
</body></html>
"""


class Handler(BaseHTTPRequestHandler):
    app: PageApp | None = None

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        self._send(
            status,
            (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        assert self.app is not None
        try:
            if parsed.path == "/":
                self._send(200, _html().encode("utf-8"), "text/html; charset=utf-8")
            elif parsed.path == "/api/pages":
                self._json(200, self.app.pages())
            elif parsed.path == "/api/page-data":
                self._json(
                    200,
                    self.app.page_data(
                        query.get("doc", [""])[0], int(query.get("page", ["0"])[0])
                    ),
                )
            elif parsed.path == "/api/structures":
                self._json(
                    200,
                    self.app.structures(
                        query.get("doc", [""])[0],
                        query=query.get("q", [""])[0],
                        page=(
                            int(query["page"][0])
                            if query.get("page", [""])[0].strip()
                            else None
                        ),
                        near_page=(
                            int(query["near_page"][0])
                            if query.get("near_page", [""])[0].strip()
                            else None
                        ),
                        limit=int(query.get("limit", ["50"])[0]),
                        offset=int(query.get("offset", ["0"])[0]),
                    ),
                )
            elif parsed.path == "/api/page":
                doc_id = query.get("doc", [""])[0]
                page = int(query.get("page", ["0"])[0])
                candidate = next(
                    (
                        item
                        for item in self.app._all_candidates()
                        if _pair_doc(item) == doc_id
                    ),
                    None,
                )
                if candidate is None:
                    raise ValueError("unknown document")
                self._send(
                    200,
                    _page_png(str(self.app._pdf(candidate)), page),
                    "image/png",
                )
            elif parsed.path == "/api/crop":
                from mbforge.foundation.layout import LibraryLayout

                doc_id = query.get("doc", [""])[0]
                name = query.get("name", [""])[0]
                path = LibraryLayout(self.app.library_root).crop(doc_id, name)
                self._send(200, path.read_bytes(), "image/png")
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
        except (ValueError, OSError, IndexError) as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        assert self.app is not None
        length = int(self.headers.get("Content-Length", "0"))
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if parsed.path == "/api/pair-decision":
                decision = self.app.save_pair(payload)
                self._json(200, {"decision": decision})
            elif parsed.path == "/api/page-annotation":
                self.app.set_page_annotation(
                    str(payload.get("doc_id") or ""),
                    int(payload.get("page") or 0),
                    str(payload.get("value") or ""),
                )
                self._json(200, {"ok": True})
            elif parsed.path == "/api/manual-pair":
                candidate = self.app.add_manual(
                    str(payload.get("doc_id") or ""), int(payload.get("page") or 0)
                )
                self._json(200, {"candidate": candidate})
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
        except (ValueError, OSError, json.JSONDecodeError) as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})


def _run_server(
    *,
    candidates: list[dict[str, Any]],
    manifest: Path,
    library_root: Path,
    work_dir: Path,
    annotator: str,
    host: str,
    port: int,
    open_browser: bool,
) -> None:
    app = PageApp(
        candidates=candidates,
        manifest_path=manifest,
        library_root=library_root,
        work_dir=work_dir,
        annotator=annotator,
    )
    Handler.app = app
    server = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{server.server_port}/?annotator={annotator}"
    print(f"page workbench {annotator}: {url}")
    print(f"state: {app.state_path}")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def _export(
    *,
    candidates: list[dict[str, Any]],
    manual: dict[str, dict[str, Any]],
    docs: dict[str, dict[str, Any]],
    understand: dict[str, Any],
    annotator: str,
    out: Path,
) -> int:
    records: list[dict[str, Any]] = []
    invalid = 0
    for candidate in [*candidates, *manual.values()]:
        prediction_id = str(candidate.get("prediction_id"))
        decision = understand.get("decisions", {}).get(prediction_id) or {}
        if decision.get("status") not in {"accepted", "absent", "insufficient"}:
            continue
        try:
            records.append(_make_gold(candidate, decision, docs, annotator=annotator))
        except ValueError as exc:
            invalid += 1
            print(f"{prediction_id}: {exc}", file=sys.stderr)
    if invalid:
        print(f"{invalid} pair(s) failed validation; nothing written", file=sys.stderr)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(f"exported {len(records)} gold records to {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidates", type=Path, default=DEFAULT_CANDIDATES)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument(
        "--library-root",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "library",
    )
    parser.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_DIR)
    parser.add_argument("--annotator", default="C")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--no-open", action="store_true")
    parser.add_argument("--export", type=Path)
    parser.add_argument("--doc-id", action="append", dest="doc_ids")
    args = parser.parse_args(argv)

    _configure_repositories()
    docs = load_manifest(args.manifest)
    raw_candidates = _load_jsonl(args.candidates)
    candidates = [
        candidate
        for candidate in raw_candidates
        if _manifest_doc(candidate, docs) is not None
    ]
    if args.doc_ids:
        wanted = set(args.doc_ids)
        candidates = [
            candidate for candidate in candidates if _pair_doc(candidate) in wanted
        ]
    if not candidates:
        print("no candidates after filtering", file=sys.stderr)
        if args.doc_ids and raw_candidates:
            available = {_pair_doc(candidate) for candidate in raw_candidates}
            missing = sorted(set(args.doc_ids) - available)
            unmanifested = sorted(
                doc_id
                for doc_id in set(args.doc_ids) & available
                if docs.get(doc_id) is None
            )
            if missing:
                print(f"  not in candidates: {', '.join(missing)}", file=sys.stderr)
            if unmanifested:
                print(
                    "  not in tests/gold/manifest.json (gold needs metadata): "
                    f"{', '.join(unmanifested)}",
                    file=sys.stderr,
                )
            print(
                "  choose a manifest document; see tests/gold/README.md",
                file=sys.stderr,
            )
        return 1
    if args.export:
        state = _load_page_state(
            _state_path(args.work_dir, args.annotator), args.annotator
        )
        return _export(
            candidates=candidates,
            manual=state["manual"],
            docs=docs,
            understand=state,
            annotator=args.annotator,
            out=args.export,
        )
    _run_server(
        candidates=candidates,
        manifest=args.manifest,
        library_root=args.library_root,
        work_dir=args.work_dir,
        annotator=args.annotator,
        host=args.host,
        port=args.port,
        open_browser=not args.no_open,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
