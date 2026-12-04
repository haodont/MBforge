"""Process-wide inference facade over the concrete model backends.

The backends are already process singletons (MolDet, MolParser, RapidOCR), but
pipeline threads used to reach them through the runtime provider directly. The
facade keeps that call surface unchanged while giving the process one owner for
backend access, per-capability call counts and cross-document batching:

- ``moldet`` / ``molparser`` / ``hiro_layout`` / ``ocr_page_text`` /
  ``ocr_crop_labels`` / ``designation_reader`` are counted proxies that forward
  every attribute and call untouched;
- ``moldet.detect_molecules`` / ``moldet.detect_molecules_batch`` and
  ``molparser.predict`` / ``molparser.predict_batch`` are *batched* calls: each
  submitted batch waits in a bounded per-model queue and is coalesced with
  other requests that name the same backend method and pass identical keyword
  arguments. A collected batch of one goes through the backend's single method,
  so a lone request sees exactly the pre-batching numeric path; a larger batch
  goes through the backend's batch method and its results are split back per
  request in input order;
- layout, OCR, crop-label and designation-read calls are counted serial
  delegations. OCR never batches, so its result semantics are untouched;
- the table reader's internal page-text OCR runs through the service-provided
  :meth:`InferenceService.read_page_text_in_boxes` /
  :meth:`InferenceService.read_page_text_lines` callbacks once
  :func:`mbforge.foundation.inference.table_ocr.configure_page_text_ocr` is
  installed by the composition root;
- ``ocr_label_reader.get_label_reader()`` returns a reader proxy whose
  ``read()`` goes through :meth:`InferenceService.read_crop_labels`, because
  call sites obtain the reader once and call it many times.

A worker thread per batched model drains the queue. Model execution is
serialized by one process-wide GPU gate, matching the backends' own lock
behavior; a batch full at ``max_batch_size`` fires immediately, a partial batch
waits at most ``max_wait_ms``. Producers block once ``max_inflight_items``
items are queued or executing. Per-item failures never fail the other requests
in the batch: a failing batch is retried item by item, and a request re-raises
only its own error.

Known Phase 1 gaps that remain, because routing them would require a broader
API change, are documented in ``docs/plan-simplified-jobs-inference.md``:
``prewarm``/``shutdown`` lifecycle calls and the raw ``get_hiro()`` /
``get_moldet()`` handles returned to callers.

Tests:
    tests/unit/inference/test_inference_service.py
    tests/unit/test_runtime_provider.py
"""

from __future__ import annotations

import contextvars
import functools
import importlib
import threading
import time
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from mbforge.foundation.inference.contracts import InferenceCapability
from mbforge.foundation.logger import get_logger

if TYPE_CHECKING:
    from mbforge.foundation.config import InferenceConfig

logger = get_logger(__name__)

#: Serializes model execution across every batch kind. The backends serialize
#: their own GPU calls already; one facade gate keeps MolDet and MolParser from
#: competing for VRAM through the scheduler as well.
_GPU_GATE = threading.Lock()

#: Observations kept per batch kind; metrics stay bounded on a long-running app.
_METRIC_SAMPLES = 64

#: The pipeline job whose thread is submitting work. Set by the job worker so
#: cancellation can drop that job's queued requests.
_CURRENT_JOB: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "mbforge_inference_job", default=None
)


class InferenceCancelledError(RuntimeError):
    """A queued inference request was cancelled before it ran."""


def _freeze(value: Any) -> Any:
    """A hashable stand-in for a keyword value, keyed by identity when needed."""
    try:
        hash(value)
    except TypeError:
        if isinstance(value, Mapping):
            return tuple(
                sorted((str(key), _freeze(item)) for key, item in value.items())
            )
        if isinstance(value, (list, tuple)):
            return tuple(_freeze(item) for item in value)
        if isinstance(value, (set, frozenset)):
            return tuple(sorted((repr(item) for item in value), key=repr))
        return ("id", id(value))
    return ("value", value)


def _kwargs_key(kwargs: Mapping[str, Any]) -> tuple[Any, ...]:
    """The identity of one request's keyword arguments for coalescing."""
    return tuple(sorted((name, _freeze(value)) for name, value in kwargs.items()))


@dataclass
class _Request:
    """One caller waiting for its own item results."""

    items: list[Any]
    kwargs: dict[str, Any]
    key: tuple[Any, ...]
    expects_list: bool
    enqueued_at: float
    results: list[Any] = field(init=False)
    errors: list[BaseException | None] = field(init=False)
    taken: int = 0
    remaining: int = 0
    error: BaseException | None = None
    cancelled: bool = False
    job_id: str | None = None
    done: threading.Event = field(default_factory=threading.Event)

    def __post_init__(self) -> None:
        self.results = [None] * len(self.items)
        self.errors = [None] * len(self.items)
        self.remaining = len(self.items)


@dataclass(frozen=True)
class _BatchSpec:
    """How one batched capability method maps onto the two backend calls."""

    kind: str
    single: str
    batch: str
    returns_list: bool
    accepts_kwargs: bool
    #: Keyword arguments the backend's *batch* method accepts but its single
    #: method does not (drop them when a one-item batch falls back to it).
    batch_only_kwargs: frozenset[str] = frozenset()


class _KindMetrics:
    """Counters for one batch kind, read by :meth:`InferenceService.metrics`."""

    __slots__ = (
        "batch_sizes",
        "batches",
        "cancelled",
        "failures",
        "infer_ms_max",
        "infer_ms_total",
        "submitted_items",
        "wait_ms_max",
        "wait_ms_total",
    )

    def __init__(self) -> None:
        self.submitted_items = 0
        self.batches = 0
        self.batch_sizes: deque[int] = deque(maxlen=_METRIC_SAMPLES)
        self.wait_ms_total = 0.0
        self.wait_ms_max = 0.0
        self.infer_ms_total = 0.0
        self.infer_ms_max = 0.0
        self.failures = 0
        self.cancelled = 0

    def snapshot(self, *, pending_items: int, inflight_items: int) -> dict[str, Any]:
        return {
            "submitted_items": self.submitted_items,
            "queued_items": pending_items,
            "pending_items": pending_items,
            "inflight_items": inflight_items,
            "batches": self.batches,
            "batch_sizes": list(self.batch_sizes),
            "wait_ms_total": round(self.wait_ms_total, 3),
            "wait_ms_max": round(self.wait_ms_max, 3),
            "infer_ms_total": round(self.infer_ms_total, 3),
            "infer_ms_max": round(self.infer_ms_max, 3),
            "failures": self.failures,
            "cancelled": self.cancelled,
        }


class _Batcher:
    """A bounded, coalescing queue for one batch kind."""

    def __init__(
        self,
        backend: Any,
        spec: _BatchSpec,
        *,
        max_batch_size: int,
        max_wait_ms: int,
        max_inflight_items: int,
    ) -> None:
        self._backend = backend
        self._spec = spec
        self._max_batch = max(1, int(max_batch_size))
        self._max_wait_s = max(0.0, float(max_wait_ms) / 1000.0)
        self._max_inflight = max(1, int(max_inflight_items))
        self._cond = threading.Condition()
        self._requests: deque[_Request] = deque()
        self._pending_items = 0
        self._inflight_items = 0
        self._closed = False
        self._worker: threading.Thread | None = None
        self._metrics = _KindMetrics()

    # -- producer side ---------------------------------------------------

    def submit(
        self,
        items: Iterable[Any],
        kwargs: Mapping[str, Any],
        *,
        expects_list: bool,
        job_id: str | None = None,
    ) -> Any:
        """Queue *items* and block for their results (or the request's error)."""
        materialized = list(items)
        if not materialized:
            return [] if expects_list else None
        request = _Request(
            items=materialized,
            kwargs=dict(kwargs),
            key=_kwargs_key(kwargs),
            expects_list=expects_list,
            enqueued_at=time.monotonic(),
            job_id=job_id,
        )
        with self._cond:
            self._start_worker_locked()
            while (
                not self._closed
                and self._inflight_items > 0
                and self._inflight_items + len(materialized) > self._max_inflight
            ):
                self._cond.wait()
            if self._closed:
                raise InferenceCancelledError(
                    f"{self._spec.kind} inference service is shut down"
                )
            self._requests.append(request)
            self._pending_items += len(materialized)
            self._inflight_items += len(materialized)
            self._metrics.submitted_items += len(materialized)
            self._cond.notify_all()
        request.done.wait()
        if request.cancelled:
            raise InferenceCancelledError(
                f"{self._spec.kind} inference request was cancelled"
            )
        if request.error is not None:
            raise request.error
        if expects_list:
            return list(request.results)
        return request.results[0]

    # -- worker side -----------------------------------------------------

    def _start_worker_locked(self) -> None:
        if self._worker is not None or self._closed:
            return
        worker = threading.Thread(
            target=self._run,
            name=f"inference-batch-{self._spec.kind}",
            daemon=True,
        )
        self._worker = worker
        worker.start()

    def _run(self) -> None:
        while True:
            with self._cond:
                batch = self._collect_locked()
            if not batch:
                return
            self._execute(batch, batch[0][0].kwargs)

    def _collect_locked(self) -> list[tuple[_Request, int]]:
        """Wait for queued work and return one coalesced batch of (request, index)."""
        while not self._closed and not self._requests:
            self._cond.wait()
        if self._closed:
            return []
        head = self._requests[0]
        key = head.key
        deadline = head.enqueued_at + self._max_wait_s
        batch: list[tuple[_Request, int]] = []
        while True:
            for request in tuple(self._requests):
                if len(batch) >= self._max_batch:
                    break
                if request.key != key:
                    continue
                while (
                    request.taken < len(request.items) and len(batch) < self._max_batch
                ):
                    batch.append((request, request.taken))
                    request.taken += 1
            self._prune_locked()
            if len(batch) >= self._max_batch or self._closed:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self._cond.wait(remaining)
        self._pending_items = max(0, self._pending_items - len(batch))
        return batch

    def _prune_locked(self) -> None:
        while self._requests and self._requests[0].taken >= len(
            self._requests[0].items
        ):
            self._requests.popleft()

    def _execute(
        self, batch: list[tuple[_Request, int]], kwargs: dict[str, Any]
    ) -> None:
        images = [request.items[index] for request, index in batch]
        started = time.monotonic()
        with _GPU_GATE:
            try:
                if len(images) == 1:
                    results: list[Any] = [self._call_single(images[0], kwargs)]
                    errors: list[BaseException | None] = [None]
                else:
                    produced = self._call_batch(images, kwargs)
                    results = list(produced)
                    if len(results) != len(images):
                        raise RuntimeError(
                            f"{self._spec.batch} returned {len(results)} results "
                            f"for {len(images)} inputs"
                        )
                    errors = [None] * len(images)
            except Exception as exc:  # noqa: BLE001 - retried per item below
                logger.warning(
                    "%s batch of %d failed (%s); retrying item by item",
                    self._spec.kind,
                    len(images),
                    exc,
                )
                results, errors = self._retry_individually(images, kwargs, exc)
        infer_ms = (time.monotonic() - started) * 1000.0
        wait_ms = (
            started - min(request.enqueued_at for request, _index in batch)
        ) * 1000.0
        for (request, index), result, item_error in zip(
            batch, results, errors, strict=True
        ):
            request.results[index] = result
            request.errors[index] = item_error
            if item_error is not None and request.error is None:
                request.error = item_error
            request.remaining -= 1
            if request.remaining == 0:
                request.done.set()
        with self._cond:
            self._inflight_items -= len(batch)
            metrics = self._metrics
            metrics.batches += 1
            metrics.batch_sizes.append(len(batch))
            metrics.wait_ms_total += wait_ms
            metrics.wait_ms_max = max(metrics.wait_ms_max, wait_ms)
            metrics.infer_ms_total += infer_ms
            metrics.infer_ms_max = max(metrics.infer_ms_max, infer_ms)
            metrics.failures += sum(
                1 for item_error in errors if item_error is not None
            )
            self._cond.notify_all()

    def _retry_individually(
        self, images: list[Any], kwargs: dict[str, Any], exc: Exception
    ) -> tuple[list[Any], list[BaseException | None]]:
        if len(images) == 1:
            return [None], [exc]
        results: list[Any] = []
        errors: list[BaseException | None] = []
        for image in images:
            try:
                results.append(self._call_single(image, kwargs))
                errors.append(None)
            except Exception as item_exc:  # noqa: BLE001 - isolate per request
                results.append(None)
                errors.append(item_exc)
        return results, errors

    def _call_single(self, image: Any, kwargs: Mapping[str, Any]) -> Any:
        single_kwargs = {
            name: value
            for name, value in kwargs.items()
            if name not in self._spec.batch_only_kwargs
        }
        return getattr(self._backend, self._spec.single)(image, **single_kwargs)

    def _call_batch(self, images: list[Any], kwargs: Mapping[str, Any]) -> Any:
        return getattr(self._backend, self._spec.batch)(images, **dict(kwargs))

    def cancel_job(self, job_id: str) -> int:
        """Cancel queued items belonging to *job_id*; return the item count."""
        if not job_id:
            return 0
        cancelled = 0
        with self._cond:
            for request in self._requests:
                if request.job_id != job_id or request.cancelled:
                    continue
                untaken = len(request.items) - request.taken
                if untaken <= 0:
                    continue
                request.cancelled = True
                request.error = InferenceCancelledError(
                    f"{self._spec.kind} inference request was cancelled"
                )
                cancelled += untaken
                request.done.set()
            if cancelled:
                self._metrics.cancelled += cancelled
                self._pending_items = max(0, self._pending_items - cancelled)
                self._inflight_items = max(0, self._inflight_items - cancelled)
                self._cond.notify_all()
        return cancelled

    # -- lifecycle / metrics --------------------------------------------

    def close(self) -> None:
        """Cancel queued requests, wake blocked producers, and stop the worker."""
        with self._cond:
            if self._closed:
                return
            self._closed = True
            cancelled_items = 0
            for request in self._requests:
                # Items already taken by an executing batch still complete
                # normally; only the items left in the queue are cancelled, so
                # the in-flight accounting stays balanced.
                untaken = len(request.items) - request.taken
                if request.cancelled or untaken == 0:
                    continue
                request.cancelled = True
                request.error = InferenceCancelledError(
                    f"{self._spec.kind} inference request was cancelled"
                )
                cancelled_items += untaken
                request.done.set()
            self._metrics.cancelled += cancelled_items
            self._pending_items = 0
            self._inflight_items -= cancelled_items
            self._requests.clear()
            self._cond.notify_all()
            worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=5.0)

    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            return self._metrics.snapshot(
                pending_items=self._pending_items,
                inflight_items=self._inflight_items,
            )


class _LazyModule:
    """Import a backend module on first attribute access (no eager weights)."""

    __slots__ = ("_import_path", "_module")

    def __init__(self, import_path: str) -> None:
        self._import_path = import_path
        self._module: Any = None

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        module = self._module
        if module is None:
            module = importlib.import_module(self._import_path)
            self._module = module
        return getattr(module, name)


class _CapabilityProxy:
    """Forward every attribute to *target*, counting calls per capability."""

    __slots__ = ("_capability", "_service", "_target")

    def __init__(
        self, service: InferenceService, capability: InferenceCapability, target: Any
    ) -> None:
        self._service = service
        self._capability = capability
        self._target = target

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._target, name)
        if not callable(value):
            return value
        service = self._service
        capability = self._capability

        @functools.wraps(value)
        def _forward(*args: Any, **kwargs: Any) -> Any:
            service._record_call(capability)
            return value(*args, **kwargs)

        return _forward

    def __dir__(self) -> list[str]:
        return dir(self._target)


class _BatchCapabilityProxy(_CapabilityProxy):
    """Capability proxy whose batchable methods go through the scheduler."""

    __slots__ = ()

    def __getattr__(self, name: str) -> Any:
        if not self._service._is_batched(self._capability, name):
            return super().__getattr__(name)
        value = getattr(self._target, name)
        service = self._service
        capability = self._capability

        @functools.wraps(value)
        def _forward(*args: Any, **kwargs: Any) -> Any:
            return service._invoke(capability, name, args, kwargs)

        return _forward


class _LabelReaderCapabilityProxy(_CapabilityProxy):
    """``ocr_label_reader`` module proxy with a facade-routed reader."""

    __slots__ = ()

    def get_label_reader(self) -> _LabelReaderProxy:
        return self._service.label_reader()


class _LabelReaderProxy:
    """The label reader surface; ``read()`` is routed through the service."""

    __slots__ = ("_reader", "_service")

    def __init__(self, service: InferenceService, reader: Any) -> None:
        self._service = service
        self._reader = reader

    def read(self, image: Any) -> Any:
        return self._service.read_crop_labels(image)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._reader, name)

    def __dir__(self) -> list[str]:
        return dir(self._reader)


class InferenceService:
    """Own the model backends and expose their calls through counted proxies."""

    def __init__(
        self,
        *,
        moldet: Any,
        molparser: Any,
        hiro_layout: Any,
        ocr_page_text: Any,
        ocr_crop_labels: Any,
        ocr_label_reader: Any,
        designation_reader: Any | None = None,
        config: InferenceConfig | None = None,
    ) -> None:
        if config is None:
            from mbforge.foundation.config import InferenceConfig

            config = InferenceConfig()
        self.config = config
        self._enabled = bool(config.enabled)
        self._backends = {
            InferenceCapability.MOLDET: moldet,
            InferenceCapability.MOLPARSER: molparser,
            InferenceCapability.HIRO_LAYOUT: hiro_layout,
            InferenceCapability.OCR_PAGE_TEXT: ocr_page_text,
            InferenceCapability.OCR_CROP_LABELS: ocr_crop_labels,
            InferenceCapability.OCR_LABEL_READER: ocr_label_reader,
            InferenceCapability.DESIGNATION_READER: (
                designation_reader
                if designation_reader is not None
                else _LazyModule("mbforge.foundation.inference.ocr.designation_decode")
            ),
        }
        self._lock = threading.Lock()
        self._counts: dict[str, int] = {}
        self._reader: Any | None = None
        self._reader_proxy: _LabelReaderProxy | None = None

        self._specs: dict[tuple[InferenceCapability, str], _BatchSpec] = {
            (InferenceCapability.MOLPARSER, "predict"): _BatchSpec(
                kind="molparser",
                single="predict",
                batch="predict_batch",
                returns_list=False,
                accepts_kwargs=False,
            ),
            (InferenceCapability.MOLPARSER, "predict_batch"): _BatchSpec(
                kind="molparser",
                single="predict",
                batch="predict_batch",
                returns_list=True,
                accepts_kwargs=False,
            ),
            (InferenceCapability.MOLDET, "detect_molecules"): _BatchSpec(
                kind="moldet",
                single="detect_molecules",
                batch="detect_molecules_batch",
                returns_list=False,
                accepts_kwargs=True,
                batch_only_kwargs=frozenset({"max_per_call"}),
            ),
            (InferenceCapability.MOLDET, "detect_molecules_batch"): _BatchSpec(
                kind="moldet",
                single="detect_molecules",
                batch="detect_molecules_batch",
                returns_list=True,
                accepts_kwargs=True,
                batch_only_kwargs=frozenset({"max_per_call"}),
            ),
        }
        # MolParser's recognizer clamps its own batches to 64 crops; the
        # service respects the same ceiling so batching never exceeds it.
        molparser_cap = min(int(config.max_batch_size), 64)
        self._batchers: dict[str, _Batcher] = {
            "molparser": _Batcher(
                molparser,
                self._specs[(InferenceCapability.MOLPARSER, "predict")],
                max_batch_size=molparser_cap,
                max_wait_ms=config.max_wait_ms,
                max_inflight_items=config.max_inflight_items,
            ),
            "moldet": _Batcher(
                moldet,
                self._specs[(InferenceCapability.MOLDET, "detect_molecules")],
                max_batch_size=config.max_batch_size,
                max_wait_ms=config.max_wait_ms,
                max_inflight_items=config.max_inflight_items,
            ),
        }

        self.moldet = _BatchCapabilityProxy(self, InferenceCapability.MOLDET, moldet)
        self.molparser = _BatchCapabilityProxy(
            self, InferenceCapability.MOLPARSER, molparser
        )
        self.hiro_layout = _CapabilityProxy(
            self, InferenceCapability.HIRO_LAYOUT, hiro_layout
        )
        self.ocr_page_text = _CapabilityProxy(
            self, InferenceCapability.OCR_PAGE_TEXT, ocr_page_text
        )
        self.ocr_crop_labels = _CapabilityProxy(
            self, InferenceCapability.OCR_CROP_LABELS, ocr_crop_labels
        )
        self.ocr_label_reader: _LabelReaderCapabilityProxy = (
            _LabelReaderCapabilityProxy(
                self, InferenceCapability.OCR_LABEL_READER, ocr_label_reader
            )
        )
        self.designation_reader = _CapabilityProxy(
            self,
            InferenceCapability.DESIGNATION_READER,
            self._backends[InferenceCapability.DESIGNATION_READER],
        )

    # -- batched dispatch ------------------------------------------------

    def _is_batched(self, capability: InferenceCapability, name: str) -> bool:
        return (capability, name) in self._specs

    def _invoke(
        self, capability: InferenceCapability, name: str, args: Any, kwargs: Any
    ) -> Any:
        """Route one batched call: shape-check it, then queue or delegate."""
        spec = self._specs[(capability, name)]
        target = self._backends[capability]
        if not self._enabled or not self._batchable(spec, args, kwargs):
            self._record_call(capability)
            return getattr(target, name)(*args, **kwargs)
        self._record_call(capability)
        if spec.returns_list:
            images = list(args[0])
            if not images:
                return []
            return self._batchers[spec.kind].submit(
                images,
                kwargs,
                expects_list=True,
                job_id=_CURRENT_JOB.get(),
            )
        return self._batchers[spec.kind].submit(
            [args[0]],
            kwargs,
            expects_list=False,
            job_id=_CURRENT_JOB.get(),
        )

    @staticmethod
    def _batchable(spec: _BatchSpec, args: tuple[Any, ...], kwargs: Any) -> bool:
        if len(args) != 1:
            return False
        if kwargs and not spec.accepts_kwargs:
            return False
        if spec.returns_list:
            return isinstance(args[0], (list, tuple))
        return True

    # -- OCR / designation routing --------------------------------------

    def read_page_text_in_boxes(
        self, image: Any, boxes: Any, *, molecule_spans: Any = ()
    ) -> Any:
        """Recognize page text in layout boxes through the counted OCR backend."""
        self._record_call(InferenceCapability.OCR_PAGE_TEXT)
        return self._backends[InferenceCapability.OCR_PAGE_TEXT].read_text_in_boxes(
            image, boxes, molecule_spans=molecule_spans
        )

    def read_page_text_cell_images(self, images: Any) -> Any:
        """OCR independent table-cell crops through the counted OCR backend."""
        self._record_call(InferenceCapability.OCR_PAGE_TEXT)
        return self._backends[InferenceCapability.OCR_PAGE_TEXT].read_cell_images(
            images
        )

    def read_page_text_lines(self, image: Any) -> Any:
        """Recognize every text line of a crop through the counted OCR engine.

        This is the whole-crop detection the table reader uses to rebuild table
        rows; routing it here keeps that internal OCR call inside the facade.
        """
        self._record_call(InferenceCapability.OCR_PAGE_TEXT)
        backend = self._backends[InferenceCapability.OCR_PAGE_TEXT]
        engine = backend._get_engine()
        if engine is None:
            return None
        result = engine(backend._to_bgr(image))
        boxes = getattr(result, "boxes", None)
        texts = getattr(result, "txts", None)
        if boxes is None or texts is None:
            return None
        lines: list[tuple[float, float, float, float, str]] = []
        for box, text in zip(list(boxes), list(texts), strict=False):
            value = str(text).strip()
            if not value:
                continue
            lines.append(
                (
                    min(point[0] for point in box),
                    min(point[1] for point in box),
                    max(point[0] for point in box),
                    max(point[1] for point in box),
                    value,
                )
            )
        return lines

    def label_reader(self) -> _LabelReaderProxy:
        """Return the cached label-reader proxy, creating it on first use."""
        self._record_call(InferenceCapability.OCR_LABEL_READER)
        with self._lock:
            if self._reader_proxy is None:
                self._reader_proxy = _LabelReaderProxy(
                    self, self._label_reader_locked()
                )
            return self._reader_proxy

    def read_crop_labels(self, image: Any) -> Any:
        """Read compound labels off *image* through the label reader backend."""
        self._record_call(InferenceCapability.OCR_LABEL_READER)
        with self._lock:
            reader = self._label_reader_locked()
        return reader.read(image)

    def _label_reader_locked(self) -> Any:
        # Caller holds ``self._lock`` so the singleton is created at most once.
        if self._reader is None:
            backend = self._backends[InferenceCapability.OCR_LABEL_READER]
            self._reader = backend.get_label_reader()
        return self._reader

    # -- counts / metrics / lifecycle -----------------------------------

    @property
    def call_counts(self) -> Mapping[str, int]:
        """Calls recorded per capability since construction or last reset."""
        with self._lock:
            return dict(self._counts)

    def reset_counts(self) -> None:
        """Clear the per-capability call counters."""
        with self._lock:
            self._counts.clear()

    def bind_job(self, job_id: str | None):
        """Bind the current thread to a job id; return the context token."""
        return _CURRENT_JOB.set(job_id)

    @staticmethod
    def release_job(token: Any) -> None:
        """Restore the previous job binding for this thread."""
        _CURRENT_JOB.reset(token)

    def cancel_job(self, job_id: str) -> int:
        """Cancel every queued inference request belonging to *job_id*."""
        return sum(batcher.cancel_job(job_id) for batcher in self._batchers.values())

    def metrics(self) -> dict[str, Any]:
        """Queue, batch and timing metrics per batched model kind."""
        snapshot: dict[str, Any] = {
            kind: batcher.snapshot() for kind, batcher in self._batchers.items()
        }
        snapshot["enabled"] = self._enabled
        return snapshot

    def shutdown(self) -> None:
        """Stop the batch workers, cancelling anything still queued."""
        for batcher in self._batchers.values():
            batcher.close()

    def _record_call(self, capability: InferenceCapability) -> None:
        name = str(capability)
        with self._lock:
            self._counts[name] = self._counts.get(name, 0) + 1


__all__ = ["InferenceCancelledError", "InferenceService"]
