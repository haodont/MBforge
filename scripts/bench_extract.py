#!/usr/bin/env python
"""Extract-stage performance baseline harness.

Runs ``run_pipeline(stage="extract")`` over a fixed patent corpus, N repeats
each, and records three things:

1. wall / per-stage time (the runner's own ``elapsed_ms``);
2. per-model call counts and elapsed time — installed by monkeypatching the
   model boundaries at runtime, so **no production file is modified**;
3. a deterministic result fingerprint (evidence geometry, molecule SMILES and
   compound labels, crop files), so a later optimization can prove "faster +
   identical results".

The counts are the point: they expose the duplicate work (each page rendered
twice, MolDet run twice per page) without reading the code.

Usage::

    uv run python scripts/bench_extract.py
    uv run python scripts/bench_extract.py --pdfs a.pdf b.pdf --repeats 3

Requires the local model weights (MolDetv2, MolParser-Mobile-V2, Hiro-Layout,
OpenCV table grid, RapidOCR) — see the Extract branch of ``docs/wiki/pipeline.md``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]

#: Default corpus — three real patents from the local e2e set.
DEFAULT_CORPUS: tuple[str, ...] = (
    ".tmp/e2e/pdfs/CN120329282A.pdf",
    ".tmp/e2e/pdfs/US20210128561A1.pdf",
    ".tmp/e2e/pdfs/WO2022152853A1.pdf",
)


class Perf:
    """Thread-safe call-count / elapsed-ms accumulator keyed by label."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._calls: dict[str, int] = {}
        self._ms: dict[str, float] = {}

    def reset(self) -> None:
        with self._lock:
            self._calls.clear()
            self._ms.clear()

    def bump(self, label: str, n: int = 1) -> None:
        with self._lock:
            self._calls[label] = self._calls.get(label, 0) + n

    def add_ms(self, label: str, ms: float) -> None:
        with self._lock:
            self._ms[label] = self._ms.get(label, 0.0) + ms

    @contextmanager
    def timer(self, label: str):
        start = time.perf_counter()
        try:
            yield
        finally:
            self.add_ms(label, (time.perf_counter() - start) * 1000.0)

    def snapshot(self) -> dict[str, dict[str, float]]:
        with self._lock:
            labels = sorted(set(self._calls) | set(self._ms))
            return {
                label: {
                    "calls": self._calls.get(label, 0),
                    "ms": round(self._ms.get(label, 0.0), 1),
                }
                for label in labels
            }


PERF = Perf()


class IntervalLog:
    """Thread-safe (start, end, label) spans for occupancy / bubble analysis.

    Counts and summed ms cannot say whether the GPU was idle: overlapping
    threads double-count summed ms. Merging the actual spans into a union is
    what turns per-boundary timings into a busy fraction and a bubble estimate.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._spans: list[tuple[float, float, str]] = []

    def reset(self) -> None:
        with self._lock:
            self._spans.clear()

    def record(self, label: str, start: float, end: float) -> None:
        with self._lock:
            self._spans.append((start, end, label))

    def spans(self) -> list[tuple[float, float, str]]:
        with self._lock:
            return list(self._spans)


INTERVALS = IntervalLog()


class _TimingGate:
    """Drop-in stand-in for the service GPU gate that records each hold.

    The gate serializes MolDet/MolParser, so at most one thread holds it at a
    time and a single ``_start`` attribute is safe. The holder's thread name
    (``inference-batch-<kind>``) names which model owned the gate.
    """

    def __init__(self, lock: Any, log: IntervalLog) -> None:
        self._lock = lock
        self._log = log
        self._start = 0.0

    def acquire(self, *args: Any, **kwargs: Any) -> bool:
        return self._lock.acquire(*args, **kwargs)

    def release(self) -> None:
        self._lock.release()

    def __enter__(self) -> _TimingGate:
        self._lock.acquire()
        self._start = time.perf_counter()
        return self

    def __exit__(self, *_exc: object) -> bool:
        kind = threading.current_thread().name.removeprefix("inference-batch-")
        self._log.record(f"gate:{kind}", self._start, time.perf_counter())
        self._lock.release()
        return False


def _union(spans: list[tuple[float, float]]) -> list[list[float]]:
    """Merge overlapping (start, end) spans into disjoint busy intervals."""
    merged: list[list[float]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def _gaps(merged: list[list[float]], wall_start: float, wall_end: float) -> list[float]:
    """Idle durations (seconds) between busy intervals, including the edges."""
    gaps: list[float] = []
    cursor = wall_start
    for start, end in merged:
        if start > cursor:
            gaps.append(start - cursor)
        cursor = max(cursor, end)
    if wall_end > cursor:
        gaps.append(wall_end - cursor)
    return gaps


def _occupancy(
    spans: list[tuple[float, float, str]], wall_start: float, wall_end: float
) -> dict[str, Any]:
    """Gate occupancy (exact) plus boundary-call activity, NOT GPU busy.

    ``gate_*`` is the serialized MolDet/MolParser scheduler hold fraction.
    ``boundary_*`` unions every model-boundary call (gate models plus
    Hiro/table-OCR/OCR). Those boundaries include substantial CPU work (masking,
    per-box loops), so the union measures "some model call was executing",
    which overstates GPU busy badly for CPU-heavy OCR. The empirical GPU busy
    fraction is the nvidia-smi ``utilization.gpu`` median recorded per run
    (``gpu.during.utilization_median``); ``no_boundary_ms`` is only the idle
    where *no* boundary call ran at all.
    """
    wall = max(wall_end - wall_start, 1e-9)
    gate = [(s, e) for s, e, label in spans if label.startswith("gate:")]
    gpu = [(s, e) for s, e, label in spans if not label.startswith("gate:")]
    gate_busy = sum(e - s for s, e in _union(gate))
    gpu_busy = sum(e - s for s, e in _union(gpu))
    by_kind: dict[str, float] = {}
    for start, end, label in spans:
        if label.startswith("gate:"):
            kind = label.removeprefix("gate:")
            by_kind[kind] = by_kind.get(kind, 0.0) + (end - start)
    gap_ms = sorted(g * 1000.0 for g in _gaps(_union(gpu), wall_start, wall_end))
    return {
        "gate_busy_ms": round(gate_busy * 1000.0, 1),
        "gate_occupancy_pct": round(100.0 * gate_busy / wall, 1),
        "gate_busy_by_kind_ms": {
            kind: round(ms * 1000.0, 1) for kind, ms in sorted(by_kind.items())
        },
        "boundary_busy_ms": round(gpu_busy * 1000.0, 1),
        "boundary_active_pct": round(100.0 * gpu_busy / wall, 1),
        "no_boundary_ms": round((wall - gpu_busy) * 1000.0, 1),
        "idle_gaps": {
            "count": len(gap_ms),
            "median_ms": round(statistics.median(gap_ms), 1) if gap_ms else 0.0,
            "max_ms": round(max(gap_ms), 1) if gap_ms else 0.0,
            "over_100ms_ms": round(sum(g for g in gap_ms if g >= 100.0), 1),
        },
    }


def _install(
    target: Any,
    attr: str,
    label: str,
    *,
    count_arg: int | None = None,
    spans: bool = False,
) -> None:
    """Wrap ``target.attr`` so each call bumps ``label`` and records its time.

    ``count_arg`` counts ``len(args[count_arg])`` as the call weight (image
    lists); ``None`` counts one per call. ``spans`` additionally records the
    call's (start, end) interval for occupancy / bubble analysis.
    """
    original = getattr(target, attr)

    def wrapper(*args, **kwargs):
        weight = 1
        if count_arg is not None and len(args) > count_arg:
            try:
                weight = len(args[count_arg])
            except TypeError:
                weight = 1
        PERF.bump(label, weight)
        start = time.perf_counter()
        try:
            with PERF.timer(label):
                return original(*args, **kwargs)
        finally:
            if spans:
                INTERVALS.record(label, start, time.perf_counter())

    setattr(target, attr, wrapper)


def install_instrumentation() -> None:
    """Install timing/counting on every model boundary (runtime monkeypatch)."""
    import pymupdf

    from mbforge.foundation.inference import (
        hiro_layout,
        moldet_v2_ft,
        molparser,
    )
    from mbforge.foundation.inference import service as inference_service
    from mbforge.foundation.inference.ocr import crop_labels, page_text
    from mbforge.service.pipeline.layout import parse as layout_parse

    # Total rasterizations (both producers) + the layout producer's own renders.
    _install(pymupdf.Page, "get_pixmap", "render.pixmap")
    _install(layout_parse, "render_page_rgb", "render.layout")
    # GPU-touching boundaries also record spans: the gate only serializes
    # MolDet/MolParser, while Hiro/table-OCR/OCR reach the GPU outside it, so gate
    # idle alone would overstate the bubble.
    _install(
        hiro_layout.HiroLayoutDetector, "predict_batch", "hiro", count_arg=1, spans=True
    )
    _install(
        moldet_v2_ft.MolDetv2Detector, "detect_batch", "moldet", count_arg=1, spans=True
    )
    _install(molparser, "predict_batch", "molparser", count_arg=0, spans=True)
    _install(page_text, "read_text_in_boxes", "ocr.page_text", spans=True)
    _install(crop_labels, "extract_label_reads", "ocr.labels", spans=True)
    if not isinstance(inference_service._GPU_GATE, _TimingGate):
        inference_service._GPU_GATE = _TimingGate(
            inference_service._GPU_GATE, INTERVALS
        )


def configure_runtime() -> None:
    """Install the repository factory + runtime provider the pipeline needs.

    Mirrors the composition root in ``mbforge.server.app.create_app``: the
    pipeline resolves its ports through both seams, so a direct
    ``run_pipeline`` call must configure them first.
    """
    from mbforge.db.sqlite.repositories import create_repositories
    from mbforge.server.runtime_provider import create_runtime_provider
    from mbforge.service.ports import (
        configure_repository_factory,
        configure_runtime_provider,
    )

    configure_repository_factory(create_repositories)
    configure_runtime_provider(create_runtime_provider())


def warm_models() -> dict[str, Any]:
    """Load every backend and run one tiny forward each (excluded from timing)."""
    import numpy as np
    from PIL import Image

    from mbforge.foundation.inference import (
        hiro_layout,
        moldet_v2_ft,
        molparser,
    )
    from mbforge.foundation.inference.ocr import crop_labels, page_text

    status: dict[str, Any] = {}
    moldet = moldet_v2_ft.get_moldet()
    status["moldet"] = moldet.is_available()
    hiro = hiro_layout.get_hiro()
    status["hiro"] = hiro.is_available()
    molparser.load()
    status["molparser"] = molparser.health().get("status")
    status["ocr.page_text"] = page_text._get_engine() is not None
    status["ocr.labels"] = crop_labels._get_engine() is not None

    blanks = np.zeros((640, 640, 3), dtype=np.uint8)
    for warm in (
        lambda: moldet.detect(np.zeros((960, 960, 3), dtype=np.uint8)),
        lambda: hiro.predict(blanks),
        lambda: molparser.predict(Image.new("RGB", (224, 224), "white")),
        lambda: page_text.read_text_in_boxes(blanks, [("r", [0, 0, 320, 320])]),
        lambda: crop_labels.extract_label_reads(Image.new("RGB", (64, 64), "white")),
    ):
        try:
            warm()
        except Exception as exc:  # noqa: BLE001 — warm-up failures must not abort
            print(f"  warm-up step failed (ignored): {exc}", file=sys.stderr)
    return status


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_sha256(value: Any) -> str:
    blob = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _run(cmd: list[str], timeout: float = 5.0) -> str | None:
    """Run a probe command and return its stdout, or ``None`` when unavailable."""
    try:
        done = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.strip()


def git_state() -> dict[str, Any]:
    """The commit and dirty-file count a baseline was measured on.

    A baseline without its code version cannot be compared to anything later,
    and an uncommitted tree is the normal state while experimenting — so the
    dirty count is recorded rather than treated as an error.
    """
    head = _run(["git", "rev-parse", "--short", "HEAD"])
    status = _run(["git", "status", "--porcelain"])
    return {
        "commit": head or None,
        "dirty_files": len(status.splitlines()) if status else 0,
    }


#: nvidia-smi fields sampled before and after each run. ``clocks_throttle_reasons``
#: is the only field that says *why* a run was slow (idle clock, thermal, power).
_GPU_FIELDS = (
    "utilization.gpu,memory.used,temperature.gpu,"
    "clocks.sm,clocks.max.sm,power.draw,clocks_throttle_reasons.active"
)


def gpu_state() -> dict[str, Any] | None:
    """One GPU sample, or ``None`` when nvidia-smi is unavailable.

    Two runs on one machine can differ by 25% purely from the desktop holding
    the GPU (measured here: 137 s vs 170 s for the same 113-page document). The
    clock, the throttle reasons and the number of *other* compute processes make
    that visible in the snapshot instead of in an argument.
    """
    raw = _run(
        ["nvidia-smi", f"--query-gpu={_GPU_FIELDS}", "--format=csv,noheader,nounits"]
    )
    if not raw:
        return None
    values = [part.strip() for part in raw.splitlines()[0].split(",")]
    sample: dict[str, Any] = dict(zip(_GPU_FIELDS.split(","), values, strict=False))
    apps = _run(["nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader"])
    sample["other_compute_processes"] = (
        max(0, len([line for line in apps.splitlines() if line.strip()]))
        if apps is not None
        else None
    )
    return sample


def env_snapshot() -> dict[str, Any]:
    """Record the environment + config that any baseline number depends on."""
    import torch

    from mbforge.foundation.config import load_global_config
    from mbforge.foundation.inference.ocr import crop_labels, page_text
    from mbforge.foundation.paths import get_model_cache_dir

    cfg = load_global_config()
    cache = Path(get_model_cache_dir())
    weights = {
        "moldet": cache / "MolDetv2" / "moldet_v2_yolo26n_960_doc.pt",
        "hiro_layout": cache / "Hiro-Layout" / "layout_model" / "RT-DETR_25.onnx",
        "molparser": cache / "MolParser-Mobile-V2" / "model.safetensors",
    }
    info: dict[str, Any] = {
        "git": git_state(),
        "python": sys.version.split()[0],
        "torch": torch.__version__,
        "cuda_available": bool(torch.cuda.is_available()),
        "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
        "config": {
            "moldet.device": cfg.moldet.device,
            "moldet.detection_dpi": cfg.moldet.detection_dpi,
            "moldet.detection_batch_size": cfg.moldet.detection_batch_size,
            "moldet.molparser_batch_size": cfg.moldet.molparser_batch_size,
            "moldet.ocr_engine": cfg.moldet.ocr_engine,
            "moldet.ocr_mode": cfg.moldet.ocr_mode,
            "moldet.ocr_workers": cfg.moldet.ocr_workers,
            "ocr.labels.torch_tuning": dict(crop_labels.TORCH_ENGINE_TUNING),
            "ocr.page_text.tuning": {
                "version": page_text.DEFAULT_OCR_VERSION,
                "model_type": page_text.DEFAULT_MODEL_TYPE,
            },
            "layout.cross_model": cfg.layout.cross_model,
            "ingest.max_concurrency": cfg.ingest.max_concurrency,
        },
        "models_sha256": {
            name: (_file_sha256(path) if path.is_file() else None)
            for name, path in weights.items()
        },
    }
    try:
        import onnxruntime as ort

        info["onnxruntime"] = ort.__version__
    except Exception:  # noqa: BLE001
        info["onnxruntime"] = None
    try:
        import ultralytics

        info["ultralytics"] = ultralytics.__version__
    except Exception:  # noqa: BLE001
        info["ultralytics"] = None
    return info


class GpuSampler:
    """Sample GPU state every few seconds *while* a run executes.

    A boundary snapshot says nothing about the run: the GPU idles between runs,
    so the clock read just before one starts is the idle clock (measured here:
    210 MHz at the boundary, 810 MHz once the models were busy). The summary
    keeps the distribution instead — minimum clock, median utilization, peak
    temperature and how many other compute processes were present — which is what
    makes two wall times comparable or explicitly not.
    """

    def __init__(self, interval: float = 5.0) -> None:
        self.interval = interval
        self.samples: list[dict[str, Any]] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> GpuSampler:
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.interval + 5)

    def _loop(self) -> None:
        while not self._stop.is_set():
            sample = gpu_state()
            if sample:
                self.samples.append(sample)
            self._stop.wait(self.interval)

    def summary(self) -> dict[str, Any] | None:
        if not self.samples:
            return None

        def _numbers(field: str) -> list[float]:
            values = []
            for sample in self.samples:
                try:
                    values.append(float(sample.get(field, "")))
                except (TypeError, ValueError):
                    continue
            return values

        clocks = _numbers("clocks.sm")
        utilization = _numbers("utilization.gpu")
        temperature = _numbers("temperature.gpu")
        others = _numbers("other_compute_processes")
        return {
            "samples": len(self.samples),
            "clocks_sm_min": min(clocks) if clocks else None,
            "clocks_sm_median": round(statistics.median(clocks), 1) if clocks else None,
            "clocks_max_sm": self.samples[0].get("clocks.max.sm"),
            "utilization_median": round(statistics.median(utilization), 1)
            if utilization
            else None,
            "temperature_max": max(temperature) if temperature else None,
            "throttle_reasons": sorted(
                {
                    sample.get("clocks_throttle_reasons.active", "")
                    for sample in self.samples
                }
            ),
            "other_compute_processes_max": int(max(others)) if others else None,
        }


def fingerprint_rows(root: Path, doc_id: str) -> dict[str, list]:
    """The raw rows a fingerprint is built from, keyed so two runs can be diffed.

    Kept separate from :func:`fingerprint` so the hashed payload is unchanged
    (ids are drop-in-able there, and adding them would rewrite every recorded
    ``*_sha256``) while a non-deterministic run can still name *which* evidence
    row moved.
    """
    rows: list[tuple] = []
    db = root / "library.db"
    if db.is_file():
        conn = sqlite3.connect(str(db))
        try:
            rows = conn.execute(
                "SELECT evidence_id, page, bbox_x0, bbox_y0, bbox_x1, bbox_y1, "
                "kind, raw_text FROM source_evidence WHERE doc_id = ? "
                "ORDER BY evidence_id",
                (doc_id,),
            ).fetchall()
        finally:
            conn.close()

    geometry: list[tuple[str, list[Any]]] = []
    molecules: list[tuple[str, list[Any]]] = []
    for eid, page, x0, y0, x1, y1, kind, raw in rows:
        rows_key = (
            eid,
            page,
            round(x0, 2),
            round(y0, 2),
            round(x1, 2),
            round(y1, 2),
            kind,
        )
        geometry.append((eid, list(rows_key)))
        if kind == "molecule":
            try:
                payload = json.loads(raw)
            except Exception:  # noqa: BLE001
                payload = {}
            props = payload.get("properties") or {}
            molecules.append(
                (
                    eid,
                    [
                        str(payload.get("smiles", "")),
                        str(payload.get("esmiles", "")),
                        str(payload.get("name", "")),
                        [str(label) for label in (props.get("ocr_labels") or [])],
                        str(props.get("ocr_labels_primary", "")),
                    ],
                )
            )

    crops: list[tuple[str, list[Any]]] = []
    doc_root = root / "storage" / doc_id
    if doc_root.is_dir():
        for path in sorted(doc_root.rglob("*")):
            # Only the crop images. ``.staging/`` also holds per-run checkpoint
            # JSON (run ids, timestamps), which must not enter the fingerprint.
            if path.is_file() and path.suffix.lower() == ".png":
                rel = str(path.relative_to(doc_root)).replace("\\", "/")
                crops.append((rel, [rel, _file_sha256(path)]))
    return {"geometry": geometry, "molecules": molecules, "crops": crops}


def fingerprint(root: Path, doc_id: str) -> dict[str, Any]:
    """Deterministic fingerprint: evidence geometry, SMILES, compound labels, crops.

    Compound labels (``name`` / ``properties.ocr_labels``) are part of it: an OCR
    tuning that silently drops or invents a compound number must not read as
    "identical results".
    """
    rows = fingerprint_rows(root, doc_id)
    geometry = [value for _key, value in rows["geometry"]]
    molecules = [value for _key, value in rows["molecules"]]
    crops = [value for _key, value in rows["crops"]]
    return {
        "evidence_rows": len(geometry),
        "molecule_rows": len(molecules),
        "crop_files": len(crops),
        "fingerprint_sha256": _canonical_sha256(
            {"geometry": geometry, "molecules": molecules, "crops": crops}
        ),
        "geometry_sha256": _canonical_sha256(geometry),
        "molecules_sha256": _canonical_sha256(molecules),
        "crops_sha256": _canonical_sha256(crops),
    }


def fingerprint_diff(
    left: Path, right: Path, doc_id: str, limit: int = 20
) -> dict[str, Any]:
    """Name the rows that differ between two runs of the same document.

    ``deterministic: false`` alone costs a full manual investigation (the state
    that produced the naming-race fix in TODO/INDEX.md). The diff is what makes a
    failure actionable: it says which evidence row moved and to what.
    """
    a_rows = fingerprint_rows(left, doc_id)
    b_rows = fingerprint_rows(right, doc_id)
    diff: dict[str, Any] = {}
    for section in ("geometry", "molecules", "crops"):
        a_map = dict(a_rows[section])
        b_map = dict(b_rows[section])
        changed = [
            {"key": key, "a": a_map.get(key), "b": b_map.get(key)}
            for key in sorted(set(a_map) | set(b_map))
            if a_map.get(key) != b_map.get(key)
        ]
        diff[section] = {
            "count": len(changed),
            "sample": changed[:limit],
            "truncated": len(changed) > limit,
        }
    return diff


def run_once(pdf: Path, doc_id: str, scratch: Path) -> dict[str, Any]:
    """Run Extract once against a fresh scratch library and capture everything."""
    from mbforge.service.pipeline.runner import run_pipeline

    if scratch.exists():
        shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(parents=True, exist_ok=True)

    PERF.reset()
    INTERVALS.reset()
    started = time.perf_counter()
    result = run_pipeline(str(pdf), str(scratch), doc_id=doc_id, stage="extract")
    ended = time.perf_counter()
    wall_ms = (ended - started) * 1000.0

    return {
        "wall_ms": round(wall_ms, 1),
        "duration_ms": result.duration_ms,
        "stage_timings": dict(result.stage_timings),
        "page_count": result.page_count,
        "perf": PERF.snapshot(),
        "occupancy": _occupancy(INTERVALS.spans(), started, ended),
        "fingerprint": fingerprint(scratch, doc_id),
    }


def _median(values: list[float]) -> float:
    return round(statistics.median(values), 1) if values else 0.0


def _aggregate(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Median wall/stage/perf across repeats; counts must be identical."""
    labels = sorted({label for run in runs for label in run["perf"]})
    perf: dict[str, Any] = {}
    for label in labels:
        perf[label] = {
            "calls": [run["perf"].get(label, {}).get("calls", 0) for run in runs],
            "median_ms": _median(
                [run["perf"].get(label, {}).get("ms", 0.0) for run in runs]
            ),
        }
    fps = [run["fingerprint"] for run in runs]
    occ = [run.get("occupancy") or {} for run in runs]
    occupancy = {
        "gate_occupancy_pct": _median([o.get("gate_occupancy_pct", 0.0) for o in occ]),
        "boundary_active_pct": _median(
            [o.get("boundary_active_pct", 0.0) for o in occ]
        ),
        "no_boundary_ms": _median([o.get("no_boundary_ms", 0.0) for o in occ]),
        "idle_over_100ms_ms": _median(
            [(o.get("idle_gaps") or {}).get("over_100ms_ms", 0.0) for o in occ]
        ),
        "smi_gpu_util_median_pct": _median(
            [
                float(
                    (run.get("gpu", {}).get("during") or {}).get("utilization_median")
                    or 0.0
                )
                for run in runs
            ]
        ),
    }
    return {
        "wall_ms": {
            "values": [run["wall_ms"] for run in runs],
            "median": _median([run["wall_ms"] for run in runs]),
        },
        "extract_ms": {
            "values": [run["stage_timings"].get("extract", 0) for run in runs],
            "median": _median([run["stage_timings"].get("extract", 0) for run in runs]),
        },
        "pages": runs[0]["page_count"] if runs else 0,
        "perf": perf,
        "occupancy": occupancy,
        "fingerprint": fps[0] if fps else {},
        "deterministic": len({fp["fingerprint_sha256"] for fp in fps}) <= 1,
        # Per-run wall + GPU context. A median alone cannot say whether the run
        # was clean, and that is the whole point of recording the machine state.
        "runs": [
            {
                "wall_ms": run["wall_ms"],
                "gpu": run.get("gpu", {}),
            }
            for run in runs
        ],
    }


def compare_with_baseline(
    previous: dict[str, Any], current: dict[str, Any]
) -> dict[str, Any]:
    """Per-model ms delta and fingerprint verdict against an earlier snapshot.

    Two baselines are only comparable when their ``models_sha256`` and corpus
    hashes match; the caller checks that and this reports the numbers either way.
    """
    out: dict[str, Any] = {}
    for name, cur in current.items():
        prev = (previous.get("results") or {}).get(name)
        if not prev:
            continue
        labels = sorted(set(prev.get("perf") or {}) | set(cur.get("perf") or {}))
        perf: dict[str, Any] = {}
        for label in labels:
            before = (prev.get("perf") or {}).get(label) or {}
            after = (cur.get("perf") or {}).get(label) or {}
            pm, cm = before.get("median_ms"), after.get("median_ms")
            perf[label] = {
                "ms_before": pm,
                "ms_after": cm,
                "delta_ms": round(cm - pm, 1)
                if isinstance(pm, (int, float)) and isinstance(cm, (int, float))
                else None,
                "calls_before": before.get("calls"),
                "calls_after": after.get("calls"),
            }
        out[name] = {
            "wall_before": (prev.get("wall_ms") or {}).get("median"),
            "wall_after": (cur.get("wall_ms") or {}).get("median"),
            "fingerprint_changed": (prev.get("fingerprint") or {}).get(
                "fingerprint_sha256"
            )
            != (cur.get("fingerprint") or {}).get("fingerprint_sha256"),
            "perf": perf,
        }
    return out


def _print_comparison(comparison: dict[str, Any]) -> None:
    for name, data in comparison.items():
        print(f"\n=== {name} vs baseline ===")
        print(
            f"  wall {data['wall_before']} -> {data['wall_after']} ms | "
            f"fingerprint {'CHANGED' if data['fingerprint_changed'] else 'identical'}"
        )
        for label, perf in data["perf"].items():
            calls = f"{perf['calls_before']}->{perf['calls_after']}"
            print(
                f"    {label:<16} {perf['ms_before']} -> {perf['ms_after']} ms "
                f"(delta {perf['delta_ms']})  calls {calls}"
            )


def _print_report(results: dict[str, Any]) -> None:
    for name, agg in results.items():
        pages = agg["pages"]
        print(
            f"\n=== {name}  ({pages} pages, {len(agg['wall_ms']['values'])} runs) ==="
        )
        print(
            f"  wall median {agg['wall_ms']['median']} ms "
            f"(min {min(agg['wall_ms']['values'])} / all {agg['wall_ms']['values']})"
        )
        print(f"  extract stage median {agg['extract_ms']['median']} ms")
        occ = agg.get("occupancy") or {}
        if occ:
            print(
                f"  gate occupancy {occ.get('gate_occupancy_pct')}% | "
                f"boundary-active {occ.get('boundary_active_pct')}% | "
                f"smi GPU util {occ.get('smi_gpu_util_median_pct')}% | "
                f"no-boundary idle {occ.get('no_boundary_ms')} ms "
                f"(>=100ms {occ.get('idle_over_100ms_ms')} ms)"
            )
        print(f"  deterministic: {agg['deterministic']}")
        for label, data in agg["perf"].items():
            calls = data["calls"]
            call_str = f"{calls[0]}" if len(set(calls)) == 1 else f"{calls}"
            print(
                f"    {label:<16} calls={call_str:<6} median={data['median_ms']:>9.1f} ms"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdfs", nargs="*", default=None, help="override corpus paths")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument(
        "--out", default="docs/qa/bench-extract-baseline.json", help="JSON output path"
    )
    parser.add_argument("--scratch", default=".tmp/bench", help="scratch root")
    parser.add_argument(
        "--compare",
        default=None,
        help="earlier baseline JSON; prints per-model ms deltas and the "
        "fingerprint verdict",
    )
    args = parser.parse_args(argv)

    raw = args.pdfs or list(DEFAULT_CORPUS)
    pdfs = [Path(p) if Path(p).is_absolute() else REPO_ROOT / p for p in raw]
    missing = [p for p in pdfs if not p.is_file()]
    if missing:
        print(
            "missing corpus PDFs:",
            *(f"  {p}" for p in missing),
            sep="\n",
            file=sys.stderr,
        )
        return 2

    print("configuring runtime...")
    configure_runtime()
    print("warming models...")
    warm_status = warm_models()
    print(f"  {warm_status}")
    install_instrumentation()

    env = env_snapshot()
    print(
        f"environment: {env['gpu']} (cuda={env['cuda_available']}), torch {env['torch']}"
    )

    scratch_root = REPO_ROOT / args.scratch
    corpus: list[dict[str, Any]] = []
    results: dict[str, Any] = {}
    failed = False

    for pdf in pdfs:
        doc_id = f"bench_{pdf.stem}"
        print(f"\nbenchmarking {pdf.name} ...")
        runs: list[dict[str, Any]] = []
        scratches: list[Path] = []
        for rep in range(args.repeats):
            scratch = scratch_root / f"{pdf.stem}_{rep}" / "library"
            try:
                sampler = GpuSampler()
                before = gpu_state()
                with sampler:
                    run = run_once(pdf, doc_id, scratch)
                run["gpu"] = {
                    "before": before,
                    "after": gpu_state(),
                    "during": sampler.summary(),
                }
            except Exception as exc:  # noqa: BLE001 — one bad doc must not abort
                print(f"  run {rep + 1} FAILED: {exc}", file=sys.stderr)
                failed = True
                break
            runs.append(run)
            scratches.append(scratch)
            during = run["gpu"].get("during") or {}
            clock = during.get("clocks_sm_median")
            max_clock = during.get("clocks_max_sm")
            occ = run.get("occupancy") or {}
            print(
                f"  run {rep + 1}: wall={run['wall_ms']:.0f} ms "
                f"extract={run['stage_timings'].get('extract', 0)} ms "
                f"molecules={run['fingerprint']['molecule_rows']} "
                f"crops={run['fingerprint']['crop_files']} "
                f"gate={occ.get('gate_occupancy_pct')}% "
                f"boundary={occ.get('boundary_active_pct')}% "
                f"smi_util={during.get('utilization_median')}% "
                f"gpu_med={clock}/{max_clock}MHz "
                f"temp_max={during.get('temperature_max')}C"
            )
        if runs:
            agg = _aggregate(runs)
            results[pdf.name] = agg
            if not agg["deterministic"]:
                print(
                    f"  !! NON-DETERMINISTIC across repeats for {pdf.name}",
                    file=sys.stderr,
                )
                if len(scratches) >= 2:
                    agg["determinism_diff"] = fingerprint_diff(
                        scratches[0], scratches[1], doc_id
                    )
                    for section, data in agg["determinism_diff"].items():
                        if not data["count"]:
                            continue
                        print(
                            f"     {section}: {data['count']} differing entr"
                            f"{'y' if data['count'] == 1 else 'ies'}",
                            file=sys.stderr,
                        )
                        for entry in data["sample"][:3]:
                            print(
                                f"       {entry['key']}: "
                                f"{str(entry['a'])[:80]} -> {str(entry['b'])[:80]}",
                                file=sys.stderr,
                            )
                failed = True
        corpus.append(
            {
                "file": pdf.name,
                "sha256": _file_sha256(pdf),
                "pages": runs[0]["page_count"] if runs else 0,
            }
        )

    comparison: dict[str, Any] = {}
    if args.compare:
        baseline_path = (
            Path(args.compare)
            if Path(args.compare).is_absolute()
            else REPO_ROOT / args.compare
        )
        try:
            baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"cannot read {baseline_path}: {exc}", file=sys.stderr)
            return 2
        comparison = compare_with_baseline(baseline, results)
        previous_weights = (baseline.get("environment") or {}).get("models_sha256")
        if previous_weights and previous_weights != env.get("models_sha256"):
            print(
                "  !! model weights differ from the baseline; numbers are not "
                "comparable",
                file=sys.stderr,
            )

    _print_report(results)
    if comparison:
        _print_comparison(comparison)

    payload = {
        "note": (
            "Extract-stage baseline. Machine-specific: numbers depend on the GPU, "
            "driver and the model weights whose sha256 are recorded here."
        ),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "environment": env,
        "warm_status": warm_status,
        "corpus": corpus,
        "results": results,
        "comparison": comparison,
    }
    out_path = Path(args.out) if Path(args.out).is_absolute() else REPO_ROOT / args.out
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"\nwrote {out_path}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
