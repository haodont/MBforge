"""Local human annotation workflow for schema-v2 activity gold.

This is a developer tool, not a product surface. It serves one small local page
that lets an annotator inspect a rendered PDF page and accept, reject or correct
one silver candidate at a time. Decisions are stored under ``--work-dir``; the
committed gold JSONL is produced only by ``--export``.

The page image is the source of truth. Silver fields are prefilled but remain
editable; accepting a candidate runs the same ``validate.py`` contract as a
hand-written gold record.

Usage::

    uv run python tests/gold/export_silver.py --out .tmp/silver.jsonl
    uv run python tests/gold/annotate.py --candidates .tmp/silver.jsonl \
        --annotator A --work-dir .tmp/gold-annotation
    # open http://127.0.0.1:8765

    uv run python tests/gold/annotate.py --annotator A \
        --work-dir .tmp/gold-annotation --export tests/gold/annotations/activity.v2.jsonl
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
import webbrowser
from datetime import date
from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
DEFAULT_MANIFEST = HERE / "manifest.json"
DEFAULT_CANDIDATES = Path(".tmp/gold-silver.jsonl")
DEFAULT_WORK_DIR = Path(".tmp/gold-annotation")

try:  # run as ``python tests/gold/annotate.py`` or import as tests.gold.annotate
    from .validate import load_manifest, validate_record
except ImportError:  # pragma: no cover - direct script execution
    from validate import load_manifest, validate_record


# ── records ─────────────────────────────────────────────────────────


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), 1
    ):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"{path}:{line_number}: invalid JSON: {exc}") from exc
        if isinstance(record, dict):
            records.append(record)
    return records


def _state_path(work_dir: Path, annotator: str) -> Path:
    safe = "".join(
        character for character in annotator if character.isalnum() or character in "-_"
    )
    if not safe:
        raise SystemExit("annotator must contain a letter or digit")
    return work_dir / f"{safe}.json"


def _load_state(path: Path, annotator: str) -> dict[str, Any]:
    if not path.is_file():
        return {"annotator": annotator, "decisions": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("decisions"), dict):
        raise SystemExit(f"{path}: invalid annotation state")
    data.setdefault("annotator", annotator)
    return data


def _save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


def _number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    try:
        return float(str(value).strip())
    except ValueError:
        return None


def _text(value: Any) -> str:
    return str(value or "").strip()


def _merge_section(
    original: dict[str, Any] | None, edits: dict[str, Any] | None
) -> dict[str, Any]:
    merged = copy.deepcopy(original) if isinstance(original, dict) else {}
    if isinstance(edits, dict):
        for key, value in edits.items():
            if value is not None:
                merged[key] = value
    return merged


def _manifest_doc(
    candidate: dict[str, Any], docs: dict[str, dict[str, Any]]
) -> dict[str, Any] | None:
    doc = candidate.get("doc") or {}
    return docs.get(str(doc.get("doc_id") or "")) or docs.get(
        str(doc.get("sha256") or "")
    )


def _gold_doc(
    candidate: dict[str, Any], manifest_doc: dict[str, Any]
) -> dict[str, Any]:
    doc = candidate.get("doc") or {}
    return {
        "doc_id": str(doc.get("doc_id") or ""),
        "sha256": str(doc.get("sha256") or ""),
        "file_name": str(doc.get("file_name") or manifest_doc.get("file_name") or ""),
        "jurisdiction": manifest_doc.get("jurisdiction", ""),
        "kind": manifest_doc.get("kind", ""),
        "language": manifest_doc.get("language", ""),
        "translation": manifest_doc.get("translation", "none"),
        "rendering": manifest_doc.get("rendering", ""),
        "chemistry_pattern": list(manifest_doc.get("chemistry_pattern") or []),
        "table_form": list(manifest_doc.get("table_form") or []),
        "family": str(manifest_doc.get("family") or ""),
    }


def _clean_value(raw: dict[str, Any]) -> dict[str, Any]:
    value = {
        "raw_text": _text(raw.get("raw_text")),
        "operator": _text(raw.get("operator")),
        "operator_original": _text(raw.get("operator_original")),
        "original_value": _number(raw.get("original_value")),
        "original_unit": _text(raw.get("original_unit")),
        "canonical_value": _number(raw.get("canonical_value")),
        "canonical_unit": _text(raw.get("canonical_unit")),
        "qualitative_value": _text(raw.get("qualitative_value")),
        "qualitative_rank": raw.get("qualitative_rank"),
        "qualitative_scheme": _text(raw.get("qualitative_scheme")),
        "qualitative_label": _text(raw.get("qualitative_label")),
    }
    if isinstance(value["qualitative_rank"], str):
        value["qualitative_rank"] = (
            int(value["qualitative_rank"])
            if value["qualitative_rank"].strip()
            else None
        )
    return value


def _clean_cell(raw: dict[str, Any]) -> dict[str, Any]:
    cell = {
        "page": raw.get("page"),
        "table_idx": raw.get("table_idx"),
        "row_idx": raw.get("row_idx"),
        "col_idx": raw.get("col_idx"),
    }
    for key in ("page", "table_idx", "row_idx", "col_idx"):
        if isinstance(cell[key], str) and cell[key].strip():
            try:
                cell[key] = int(cell[key])
            except ValueError:
                cell[key] = None
        elif cell[key] == "":
            cell[key] = None
    return cell


def _clean_edits(
    candidate: dict[str, Any], edits: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    anchor = _merge_section(candidate.get("anchor"), edits.get("anchor"))
    subject = _merge_section(candidate.get("subject"), edits.get("subject"))
    measurement = _merge_section(candidate.get("measurement"), edits.get("measurement"))

    for section in (anchor, subject):
        if not section.get("bbox"):
            continue
        try:
            section["bbox"] = [float(value) for value in section["bbox"]]
        except (TypeError, ValueError):
            section["bbox"] = []
    if subject and not subject.get("smiles") and not subject.get("inchikey"):
        subject = {}
    if measurement.get("value") is not None:
        measurement["value"] = _clean_value(measurement["value"])
    if measurement.get("cell") is not None:
        measurement["cell"] = _clean_cell(measurement["cell"])
    return anchor, subject, measurement


def _make_gold(
    candidate: dict[str, Any],
    decision: dict[str, Any],
    docs: dict[str, dict[str, Any]],
    *,
    annotator: str,
) -> dict[str, Any]:
    status = decision.get("status")
    if status not in {"accepted", "absent", "insufficient"}:
        raise ValueError(f"cannot export status {status!r}")
    manifest_doc = _manifest_doc(candidate, docs)
    if manifest_doc is None:
        raise ValueError("document is not in tests/gold/manifest.json")
    anchor, subject, measurement = _clean_edits(candidate, decision.get("edits") or {})
    if not isinstance(anchor.get("bbox"), list):
        raise ValueError("anchor bbox is required")
    if not anchor.get("evidence_id"):
        raise ValueError("anchor evidence_id is required")
    page = anchor.get("page") or (measurement.get("cell") or {}).get("page")
    if not isinstance(page, int):
        raise ValueError("anchor page is required")
    page_annotation = decision.get("page_annotation") or "targeted"
    if page_annotation not in {"exhaustive", "targeted"}:
        raise ValueError("page_annotation must be exhaustive or targeted")

    evidence_ids = [str(anchor["evidence_id"])]
    gold: dict[str, Any] = {
        "gold_id": (
            f"{candidate.get('doc', {}).get('doc_id')}:p{page}:"
            f"{anchor.get('label_key') or 'unknown'}:measured_as:"
            f"{(measurement.get('measurement_id') or candidate.get('prediction_id'))}"
        ),
        "schema_version": 2,
        "doc": _gold_doc(candidate, manifest_doc),
        "page_annotation": page_annotation,
        "anchor": anchor,
        "relation_type": "measured_as",
        "gold_status": "present",
        "evidence_ids": evidence_ids,
        "geometry_complete": bool(anchor.get("bbox")),
        "annotation": {
            "annotator": annotator,
            "adjudicator": decision.get("adjudicator"),
            "version": 1,
            "created": decision.get("created") or date.today().isoformat(),
        },
        "notes": _text(decision.get("notes")),
    }
    if status == "accepted":
        if not subject:
            raise ValueError("accepted record requires a structure")
        if not subject.get("bbox") or not subject.get("evidence_id"):
            raise ValueError(
                "accepted record requires structure bbox/evidence; "
                "mark insufficient if the page does not print it"
            )
        if not measurement.get("metric") or not (measurement.get("value") or {}).get(
            "raw_text"
        ):
            raise ValueError("accepted record requires metric and raw value")
        if not measurement.get("evidence_ids"):
            raise ValueError("accepted record requires measurement evidence")
        if not (measurement.get("cell") or {}).get("page"):
            raise ValueError("accepted record requires a measurement cell page")
        subject["kind"] = "molecule"
        gold["subject"] = subject
        gold["measurement"] = measurement
        gold["evidence_ids"] = list(
            dict.fromkeys(
                evidence_ids
                + [str(subject["evidence_id"])]
                + [str(item) for item in measurement["evidence_ids"]]
            )
        )
        gold["verification"] = {
            "status": "corroborated",
            "sources": [
                {
                    "source": "human_confirm",
                    "result": "pass",
                    "detail": f"human annotation by {annotator}",
                }
            ],
        }
    elif status == "insufficient":
        gold["gold_status"] = "insufficient_evidence"
        gold["verification"] = {
            "status": "insufficient_evidence",
            "sources": [
                {
                    "source": "human_confirm",
                    "result": "not_run",
                    "detail": f"human annotation by {annotator}",
                }
            ],
        }
    else:  # absent
        gold["gold_status"] = "absent"

    errors = validate_record(gold, docs)
    if errors:
        raise ValueError("; ".join(errors))
    return gold


# ── PDF pages ───────────────────────────────────────────────────────


def _pdf_path(library_root: Path, candidate: dict[str, Any]) -> Path:
    doc = candidate.get("doc") or {}
    doc_id = str(doc.get("doc_id") or "")
    file_name = str(doc.get("file_name") or "")
    if not doc_id or not file_name:
        raise ValueError("candidate is missing doc id/file name")
    path = library_root / "storage" / doc_id / file_name
    if not path.is_file():
        raise ValueError(f"stored PDF not found: {path}")
    return path


@lru_cache(maxsize=256)
def _page_meta(path_text: str, page_number: int) -> tuple[float, float]:
    import pymupdf

    with pymupdf.open(path_text) as document:
        page = document[page_number - 1]
        return float(page.rect.width), float(page.rect.height)


@lru_cache(maxsize=64)
def _page_png(path_text: str, page_number: int) -> bytes:
    import pymupdf

    with pymupdf.open(path_text) as document:
        page = document[page_number - 1]
        return page.get_pixmap(dpi=150).tobytes("png")


# ── HTTP API ────────────────────────────────────────────────────────


class AnnotationApp:
    def __init__(
        self,
        *,
        candidates: list[dict[str, Any]],
        manifest_path: Path,
        library_root: Path,
        work_dir: Path,
        annotator: str,
    ) -> None:
        self.candidates = candidates
        self.by_id = {
            str(candidate.get("prediction_id")): candidate for candidate in candidates
        }
        self.docs = load_manifest(manifest_path)
        self.library_root = library_root
        self.work_dir = work_dir
        self.annotator = annotator
        self.state_path = _state_path(work_dir, annotator)
        self.state = _load_state(self.state_path, annotator)

    def _decision(self, prediction_id: str) -> dict[str, Any]:
        return self.state["decisions"].get(prediction_id) or {"status": "pending"}

    def _task(self, candidate: dict[str, Any]) -> dict[str, Any]:
        doc = candidate.get("doc") or {}
        page = (candidate.get("anchor") or {}).get("page")
        meta: tuple[float, float] | None = None
        if isinstance(page, int):
            try:
                meta = _page_meta(str(_pdf_path(self.library_root, candidate)), page)
            except (OSError, ValueError, IndexError):
                meta = None
        return {
            "id": candidate.get("prediction_id"),
            "candidate": candidate,
            "decision": self._decision(str(candidate.get("prediction_id"))),
            "page_width": meta[0] if meta else None,
            "page_height": meta[1] if meta else None,
            "page_url": (
                f"/api/page?doc={doc.get('doc_id')}&page={page}" if meta else None
            ),
            "manifest_doc": _manifest_doc(candidate, self.docs),
        }

    def tasks(self) -> dict[str, Any]:
        tasks = [self._task(candidate) for candidate in self.candidates]
        counts: dict[str, int] = {}
        for task in tasks:
            status = (task["decision"] or {}).get("status", "pending")
            counts[status] = counts.get(status, 0) + 1
        return {
            "annotator": self.annotator,
            "tasks": tasks,
            "counts": counts,
            "state_path": str(self.state_path),
        }

    def page(self, doc_id: str, page: int) -> bytes:
        candidate = next(
            (
                candidate
                for candidate in self.candidates
                if (candidate.get("doc") or {}).get("doc_id") == doc_id
            ),
            None,
        )
        if candidate is None:
            raise ValueError("unknown document")
        return _page_png(str(_pdf_path(self.library_root, candidate)), page)

    def save(self, payload: dict[str, Any]) -> dict[str, Any]:
        prediction_id = str(payload.get("prediction_id") or "")
        candidate = self.by_id.get(prediction_id)
        if candidate is None:
            raise ValueError("unknown candidate")
        status = str(payload.get("status") or "pending")
        if status not in {"pending", "accepted", "absent", "insufficient", "skipped"}:
            raise ValueError("unknown decision status")
        decision: dict[str, Any] = {
            "status": status,
            "page_annotation": payload.get("page_annotation") or "targeted",
            "edits": payload.get("edits") or {},
            "notes": _text(payload.get("notes")),
            "updated": date.today().isoformat(),
        }
        if status in {"accepted", "absent", "insufficient"}:
            gold = _make_gold(candidate, decision, self.docs, annotator=self.annotator)
            decision["gold"] = gold
        self.state["decisions"][prediction_id] = decision
        _save_state(self.state_path, self.state)
        return decision


def _html() -> str:
    return """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>MBForge gold annotator</title>
<style>
:root { color-scheme: light dark; --bg:#fafafa; --fg:#111; --muted:#666;
  --border:#d0d0d0; --surface:#fff; --accent:#0b6bcb; --ok:#16794b;
  --warn:#a65b00; --err:#b42318; }
@media (prefers-color-scheme: dark) { :root { --bg:#111; --fg:#eee;
  --muted:#aaa; --border:#444; --surface:#1b1b1b; --accent:#6aa9ff;
  --ok:#58d68d; --warn:#f5b041; --err:#ff7b72; } }
* { box-sizing: border-box; }
body { margin:0; font:14px/1.4 system-ui, sans-serif; background:var(--bg);
  color:var(--fg); }
header { display:flex; gap:16px; align-items:center; padding:10px 16px;
  border-bottom:1px solid var(--border); background:var(--surface); }
header h1 { font-size:16px; margin:0; }
main { display:grid; grid-template-columns:minmax(0,1fr) 430px;
  height:calc(100vh - 53px); }
#viewer { overflow:auto; padding:16px; background:#777; }
#stage { position:relative; width:fit-content; margin:auto; }
#page { display:block; max-width:100%; }
.overlay { position:absolute; border:2px solid var(--accent); background:
  color-mix(in srgb, var(--accent) 14%, transparent); pointer-events:none; }
.overlay.structure { border-color:var(--ok); background:
  color-mix(in srgb, var(--ok) 16%, transparent); }
.overlay span { position:absolute; left:0; top:-20px; padding:0 4px;
  font-size:11px; background:var(--surface); color:var(--fg);
  white-space:nowrap; }
#panel { overflow:auto; padding:16px; border-left:1px solid var(--border);
  background:var(--surface); }
.row { display:grid; grid-template-columns:120px 1fr; gap:8px;
  margin:6px 0; align-items:start; }
.row label { color:var(--muted); }
input, select, textarea { width:100%; padding:5px 7px; border:1px solid
  var(--border); border-radius:4px; background:var(--bg); color:var(--fg);
  font:inherit; }
textarea { min-height:70px; }
.bbox { display:grid; grid-template-columns:repeat(4,1fr); gap:4px; }
.actions { display:flex; flex-wrap:wrap; gap:8px; margin-top:14px; }
button { padding:8px 12px; border:1px solid var(--border); border-radius:5px;
  background:var(--bg); color:var(--fg); cursor:pointer; }
button.primary { border-color:var(--accent); background:var(--accent);
  color:white; }
button.ok { border-color:var(--ok); }
button.warn { border-color:var(--warn); }
#message { min-height:20px; margin-top:10px; white-space:pre-wrap; }
#message.error { color:var(--err); }
#message.ok { color:var(--ok); }
.muted { color:var(--muted); }
.badge { padding:2px 7px; border:1px solid var(--border); border-radius:999px;
  font-size:12px; }
#status { margin-left:auto; color:var(--muted); }
</style>
</head>
<body>
<header>
  <h1>Gold annotator</h1>
  <span id="annotator" class="badge"></span>
  <span id="status" class="muted"></span>
</header>
<main>
  <section id="viewer"><div id="stage"><img id="page" alt="page"></div></section>
  <aside id="panel">
    <div id="candidate"></div>
    <div class="row"><label>Page annotation</label>
      <select id="page_annotation">
        <option value="targeted">targeted</option>
        <option value="exhaustive">exhaustive</option>
      </select>
    </div>
    <div class="row"><label>Notes</label><textarea id="notes"></textarea></div>
    <div class="actions">
      <button class="primary" id="accept">Accept</button>
      <button class="warn" id="insufficient">Insufficient</button>
      <button class="warn" id="absent">Absent</button>
      <button id="skip">Skip</button>
      <button id="prev">← Prev</button>
      <button id="next">Next →</button>
    </div>
    <div id="message"></div>
    <p class="muted">Page image is truth. Accept validates the v2 gold contract;
      missing structure geometry must be marked insufficient.</p>
  </aside>
</main>
<script>
const annotator = new URLSearchParams(location.search).get("annotator") || "A";
let tasks = [], index = 0, counts = {};
const $ = (id) => document.getElementById(id);
const val = (id) => $(id).value;
const num = (id) => val(id) === "" ? null : Number(val(id));

function field(label, id, value, type = "text") {
  return `<div class="row"><label>${label}</label>` +
    `<input id="${id}" type="${type}" value="${escapeAttr(value ?? "")}"></div>`;
}
function select(label, id, value, options) {
  return `<div class="row"><label>${label}</label><select id="${id}">` +
    options.map(([v, text]) => `<option value="${v}" ${v === value ? "selected" : ""}>${text}</option>`).join("") +
    "</select></div>";
}
function bboxInputs(prefix, bbox) {
  const values = Array.isArray(bbox) ? bbox : ["", "", "", ""];
  return `<div class="row"><label>bbox</label><div class="bbox">` +
    ["x0", "y0", "x1", "y1"].map((name, i) =>
      `<input id="${prefix}_${name}" type="number" step="0.01" value="${values[i]}" aria-label="${prefix} ${name}">`
    ).join("") + "</div></div>";
}
function escapeAttr(value) {
  return String(value).replaceAll("&", "&amp;").replaceAll('"', "&quot;")
    .replaceAll("<", "&lt;").replaceAll(">", "&gt;");
}
function bbox(prefix) {
  return ["x0", "y0", "x1", "y1"].map((name) => num(`${prefix}_${name}`));
}
function setMessage(text, kind = "") {
  $("message").textContent = text;
  $("message").className = kind;
}
function current() { return tasks[index]; }

function render() {
  const task = current();
  if (!task) {
    $("candidate").innerHTML = "<p>No candidates.</p>";
    $("page").removeAttribute("src");
    return;
  }
  const c = task.candidate;
  const d = task.decision || {};
  const edits = d.edits || {};
  const anchor = {...(c.anchor || {}), ...(edits.anchor || {})};
  const subject = {...(c.subject || {}), ...(edits.subject || {})};
  const measurement = {...(c.measurement || {}), ...(edits.measurement || {})};
  const value = {...((c.measurement || {}).value || {}), ...(measurement.value || {})};
  const cell = {...((c.measurement || {}).cell || {}), ...(measurement.cell || {})};
  const assay = {...((c.measurement || {}).assay || {}), ...(measurement.assay || {})};
  $("annotator").textContent = task.manifest_doc ? "in manifest" : "NOT IN MANIFEST";
  $("status").textContent = `${index + 1}/${tasks.length}  ` +
    Object.entries(counts).map(([k, v]) => `${k}:${v}`).join("  ");

  $("candidate").innerHTML =
    `<h3>${escapeAttr(c.anchor?.label_raw || "candidate")}</h3>` +
    `<p class="muted">${escapeAttr(c.prediction_id)}<br>${escapeAttr(task.manifest_doc?.file_name || c.doc?.file_name || "")} p${c.anchor?.page || "?"}</p>` +
    field("label raw", "label_raw", anchor.label_raw) +
    field("label key", "label_key", anchor.label_key) +
    bboxInputs("anchor", anchor.bbox) +
    `<hr>` +
    field("SMILES", "smiles", subject.smiles) +
    field("E-SMILES", "esmiles", subject.esmiles) +
    select("identity", "identity_level", subject.identity_level || "connectivity",
      [["connectivity","connectivity"], ["exact_stereo","exact_stereo"],
       ["exact_isotopes","exact_isotopes"], ["parent_after_desalting","parent_after_desalting"],
       ["tautomer_collapsed","tautomer_collapsed"]]) +
    bboxInputs("subject", subject.bbox) +
    `<hr>` +
    field("metric", "metric", measurement.metric) +
    field("raw value", "raw_text", value.raw_text) +
    field("operator", "operator", value.operator) +
    field("original value", "original_value", value.original_value, "number") +
    field("original unit", "original_unit", value.original_unit) +
    field("canonical value", "canonical_value", value.canonical_value, "number") +
    field("canonical unit", "canonical_unit", value.canonical_unit) +
    field("qualitative value", "qualitative_value", value.qualitative_value) +
    field("qualitative rank", "qualitative_rank", value.qualitative_rank, "number") +
    field("qualitative scheme", "qualitative_scheme", value.qualitative_scheme) +
    field("qualitative label", "qualitative_label", value.qualitative_label) +
    field("assay target", "assay_target", assay.target) +
    field("assay system", "assay_system", assay.system) +
    field("assay method", "assay_method", assay.method) +
    `<p class="muted">cell: page ${cell.page ?? "?"}, table ${cell.table_idx ?? "?"}, ` +
    `row ${cell.row_idx ?? "?"}, col ${cell.col_idx ?? "?"}</p>`;

  $("page_annotation").value = d.page_annotation || "targeted";
  $("notes").value = d.notes || "";
  setMessage(d.status && d.status !== "pending" ? `saved: ${d.status}` : "");

  const stage = $("stage");
  stage.querySelectorAll(".overlay").forEach((node) => node.remove());
  const image = $("page");
  if (task.page_url) {
    image.onload = () => drawOverlays(task, anchor, subject);
    image.src = task.page_url;
    requestAnimationFrame(() => drawOverlays(task, anchor, subject));
    image.decode?.().then(() => drawOverlays(task, anchor, subject)).catch(() => {});
  } else {
    image.removeAttribute("src");
  }
}

function drawOverlays(task, anchor, subject) {
  const stage = $("stage");
  const image = $("page");
  const width = task.page_width;
  const height = task.page_height;
  if (!width || !height || !image.clientWidth) return;
  stage.style.width = `${image.clientWidth}px`;
  stage.style.height = `${image.clientHeight}px`;
  const add = (box, className, label) => {
    if (!Array.isArray(box) || box.length !== 4) return;
    const [x0, y0, x1, y1] = box;
    const node = document.createElement("div");
    node.className = `overlay ${className}`;
    node.style.left = `${(x0 / width) * 100}%`;
    node.style.top = `${((height - y1) / height) * 100}%`;
    node.style.width = `${((x1 - x0) / width) * 100}%`;
    node.style.height = `${((y1 - y0) / height) * 100}%`;
    const span = document.createElement("span");
    span.textContent = label;
    node.appendChild(span);
    stage.appendChild(node);
  };
  add(anchor.bbox, "", "anchor");
  add(subject.bbox, "structure", "structure");
}

function collect() {
  const anchorBbox = bbox("anchor");
  const subjectBbox = bbox("subject");
  return {
    anchor: {
      label_raw: val("label_raw"),
      label_key: val("label_key"),
      bbox: anchorBbox,
    },
    subject: {
      kind: "molecule",
      smiles: val("smiles"),
      esmiles: val("esmiles"),
      identity_level: val("identity_level"),
      bbox: subjectBbox,
    },
    measurement: {
      metric: val("metric"),
      measurement_kind: val("qualitative_value") ? "qualitative" : "quantitative",
      value: {
        raw_text: val("raw_text"),
        operator: val("operator"),
        original_value: num("original_value"),
        original_unit: val("original_unit"),
        canonical_value: num("canonical_value"),
        canonical_unit: val("canonical_unit"),
        qualitative_value: val("qualitative_value"),
        qualitative_rank: num("qualitative_rank"),
        qualitative_scheme: val("qualitative_scheme"),
        qualitative_label: val("qualitative_label"),
      },
      cell: current().candidate.measurement?.cell || {},
      assay: {
        target: val("assay_target"),
        system: val("assay_system"),
        method: val("assay_method"),
      },
    },
  };
}

async function save(status) {
  const task = current();
  if (!task) return;
  setMessage("saving…");
  try {
    const response = await fetch("/api/decision", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        annotator, prediction_id: task.id, status,
        page_annotation: $("page_annotation").value,
        edits: collect(), notes: $("notes").value,
      }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "save failed");
    task.decision = data.decision;
    counts = data.counts || counts;
    setMessage(`saved: ${status}`, "ok");
    if (status !== "skip") nextPending();
  } catch (error) {
    setMessage(error.message, "error");
  }
}

function nextPending() {
  for (let step = 1; step <= tasks.length; step++) {
    const candidate = (index + step) % tasks.length;
    if ((tasks[candidate].decision?.status || "pending") === "pending") {
      index = candidate;
      render();
      return;
    }
  }
  setMessage("all candidates decided", "ok");
}

$("accept").onclick = () => save("accepted");
$("absent").onclick = () => save("absent");
$("insufficient").onclick = () => save("insufficient");
$("skip").onclick = () => save("skipped");
$("prev").onclick = () => { index = (index - 1 + tasks.length) % tasks.length; render(); };
$("next").onclick = () => { index = (index + 1) % tasks.length; render(); };

fetch(`/api/tasks?annotator=${encodeURIComponent(annotator)}`)
  .then((response) => response.json())
  .then((data) => {
    tasks = data.tasks;
    counts = data.counts;
    const firstPending = tasks.findIndex((task) => (task.decision?.status || "pending") === "pending");
    index = firstPending >= 0 ? firstPending : 0;
    render();
  })
  .catch((error) => setMessage(error.message, "error"));
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    app: AnnotationApp | None = None

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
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
        if parsed.path == "/":
            self._send(200, _html().encode("utf-8"), "text/html; charset=utf-8")
            return
        if parsed.path == "/api/tasks":
            assert self.app is not None
            self._json(200, self.app.tasks())
            return
        if parsed.path == "/api/page":
            assert self.app is not None
            query = parse_qs(parsed.query)
            try:
                doc_id = query.get("doc", [""])[0]
                page = int(query.get("page", ["0"])[0])
                assert self.app is not None
                data = self.app.page(doc_id, page)
            except (ValueError, OSError, IndexError) as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send(200, data, "image/png")
            return
        self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/api/decision":
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        assert self.app is not None
        length = int(self.headers.get("Content-Length", "0"))
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            decision = self.app.save(payload)
            counts: dict[str, int] = {}
            for candidate in self.app.candidates:
                status = (
                    self.app.state["decisions"]
                    .get(str(candidate.get("prediction_id")), {})
                    .get("status", "pending")
                )
                counts[status] = counts.get(status, 0) + 1
        except (ValueError, OSError, json.JSONDecodeError) as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        self._json(200, {"decision": decision, "counts": counts})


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
    app = AnnotationApp(
        candidates=candidates,
        manifest_path=manifest,
        library_root=library_root,
        work_dir=work_dir,
        annotator=annotator,
    )
    Handler.app = app
    server = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{server.server_port}/?annotator={annotator}"
    print(f"annotator {annotator}: {url}")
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
    manifest: Path,
    work_dir: Path,
    annotator: str,
    out: Path,
) -> int:
    docs = load_manifest(manifest)
    state = _load_state(_state_path(work_dir, annotator), annotator)
    records: list[dict[str, Any]] = []
    invalid = 0
    for candidate in candidates:
        prediction_id = str(candidate.get("prediction_id"))
        decision = state["decisions"].get(prediction_id) or {}
        if decision.get("status") not in {"accepted", "absent", "insufficient"}:
            continue
        try:
            records.append(_make_gold(candidate, decision, docs, annotator=annotator))
        except ValueError as exc:
            invalid += 1
            print(f"{prediction_id}: {exc}", file=sys.stderr)
    if invalid:
        print(
            f"{invalid} decision(s) failed validation; nothing written", file=sys.stderr
        )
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
    parser.add_argument("--annotator", default="A")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-open", action="store_true")
    parser.add_argument("--export", type=Path)
    parser.add_argument("--doc-id", action="append", dest="doc_ids")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args(argv)

    if args.export:
        records = _load_jsonl(args.candidates)
        if args.doc_ids:
            wanted = set(args.doc_ids)
            records = [
                record
                for record in records
                if (record.get("doc") or {}).get("doc_id") in wanted
            ]
        if args.limit is not None:
            records = records[: args.limit]
        return _export(
            candidates=records,
            manifest=args.manifest,
            work_dir=args.work_dir,
            annotator=args.annotator,
            out=args.export,
        )

    candidates = _load_jsonl(args.candidates)
    manifest_docs = load_manifest(args.manifest)
    candidates = [
        candidate
        for candidate in candidates
        if _manifest_doc(candidate, manifest_docs) is not None
    ]
    if args.doc_ids:
        wanted = set(args.doc_ids)
        candidates = [
            candidate
            for candidate in candidates
            if (candidate.get("doc") or {}).get("doc_id") in wanted
        ]
    if args.limit is not None:
        candidates = candidates[: args.limit]
    if not candidates:
        print("no candidates", file=sys.stderr)
        return 1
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
