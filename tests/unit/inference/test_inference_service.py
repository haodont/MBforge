"""InferenceService facade: delegation, counters and the label-reader proxy.

Every backend here is a fake object, so these tests never import model weights
or touch the network.
"""

from __future__ import annotations

import inspect
import threading
import time
from typing import Any

import pytest

from mbforge.foundation.config import InferenceConfig
from mbforge.foundation.inference.contracts import CAPABILITIES
from mbforge.foundation.inference.service import (
    InferenceCancelledError,
    InferenceService,
)

#: Capability attribute -> the backend entry point the pipeline calls on it.
_ENTRY_POINTS = {
    "moldet": "detect_molecules",
    "molparser": "predict",
    "hiro_layout": "detect_regions",
    "ocr_page_text": "read_text_in_boxes",
    "ocr_crop_labels": "extract_label_reads",
}


class _Recorder:
    """Backend double: every attribute is a recording function."""

    def __init__(self, result: Any) -> None:
        self.result = result
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)

        def _call(*args: Any, **kwargs: Any) -> Any:
            self.calls.append((name, args, kwargs))
            return self.result

        return _call


class _FakeReader:
    """Minimal stand-in for the crop-label ``LabelReader``."""

    engine_name = "onnx"
    mode = "inprocess"

    def __init__(self) -> None:
        self.reads: list[Any] = []
        self.unloaded = False

    def read(self, image: Any) -> Any:
        self.reads.append(image)
        return [("1a", 0.99, (1, 2, 3, 4), True)]

    def is_available(self) -> bool:
        return True

    def unload(self) -> None:
        self.unloaded = True


class _LabelReaderModule:
    """Minimal stand-in for ``ocr.label_reader``."""

    def __init__(self, reader: _FakeReader) -> None:
        self.reader = reader
        self.get_calls = 0

    def get_label_reader(self) -> _FakeReader:
        self.get_calls += 1
        return self.reader

    def health(self) -> dict[str, str]:
        return {"status": "ready"}


def _service() -> tuple[InferenceService, dict[str, Any], _FakeReader, Any]:
    backends: dict[str, Any] = {
        name: _Recorder(object()) for name in _ENTRY_POINTS.values()
    }
    reader = _FakeReader()
    label_reader_module = _LabelReaderModule(reader)
    service = InferenceService(
        moldet=backends["detect_molecules"],
        molparser=backends["predict"],
        hiro_layout=backends["detect_regions"],
        ocr_page_text=backends["read_text_in_boxes"],
        ocr_crop_labels=backends["extract_label_reads"],
        ocr_label_reader=label_reader_module,
    )
    return service, backends, reader, label_reader_module


def test_every_capability_exposes_a_proxy_over_its_backend() -> None:
    service, backends, _, _ = _service()
    image = object()

    for capability, entry_point in _ENTRY_POINTS.items():
        proxy = getattr(service, capability)
        result = getattr(proxy, entry_point)(image, threshold=0.5)
        backend = backends[entry_point]
        assert result is backend.result
        assert backend.calls == [(entry_point, (image,), {"threshold": 0.5})]
        assert service.call_counts[capability] == 1


def test_unlisted_attributes_delegate_without_counting() -> None:
    service, _, _, _ = _service()

    assert service.ocr_label_reader.health() == {"status": "ready"}
    assert service.call_counts.get("ocr_label_reader", 0) == 1

    assert service.molparser.health() is not None
    assert service.call_counts.get("molparser", 0) == 1


def test_non_callable_attributes_are_returned_unchanged() -> None:
    class _Backend:
        version = "1.2.3"

    service = InferenceService(
        moldet=_Backend(),
        molparser=_Backend(),
        hiro_layout=_Backend(),
        ocr_page_text=_Backend(),
        ocr_crop_labels=_Backend(),
        ocr_label_reader=_Backend(),
    )

    assert service.moldet.version == "1.2.3"
    assert service.call_counts == {}


def test_proxy_preserves_the_backend_signature() -> None:
    class _Moldet:
        def detect_molecules(self, image: Any, *, threshold: float = 0.5) -> Any:
            return image

    service = InferenceService(
        moldet=_Moldet(),
        molparser=_Moldet(),
        hiro_layout=_Moldet(),
        ocr_page_text=_Moldet(),
        ocr_crop_labels=_Moldet(),
        ocr_label_reader=_Moldet(),
    )

    expected = inspect.signature(_Moldet().detect_molecules)
    assert inspect.signature(service.moldet.detect_molecules) == expected


def test_backend_exceptions_propagate_after_counting() -> None:
    class _Boom:
        def predict(self, image: Any) -> Any:
            raise ValueError("bad crop")

    service = InferenceService(
        moldet=_Boom(),
        molparser=_Boom(),
        hiro_layout=_Boom(),
        ocr_page_text=_Boom(),
        ocr_crop_labels=_Boom(),
        ocr_label_reader=_Boom(),
    )

    with pytest.raises(ValueError, match="bad crop"):
        service.molparser.predict(object())
    assert service.call_counts == {"molparser": 1}


def test_counts_are_per_capability_snapshots_and_reset() -> None:
    service, _, _, _ = _service()
    image = object()

    service.moldet.detect_molecules(image)
    service.moldet.detect_molecules(image)
    service.hiro_layout.get_hiro()

    counts = service.call_counts
    assert counts == {"moldet": 2, "hiro_layout": 1}
    counts.clear()
    assert service.call_counts == {"moldet": 2, "hiro_layout": 1}

    service.reset_counts()
    assert service.call_counts == {}


def test_every_contract_capability_has_a_proxy() -> None:
    service, _, _, _ = _service()

    assert {str(capability) for capability in CAPABILITIES} == {
        "moldet",
        "molparser",
        "hiro_layout",
        "ocr_page_text",
        "ocr_crop_labels",
        "ocr_label_reader",
        "designation_reader",
    }
    for capability in CAPABILITIES:
        assert hasattr(service, str(capability))


def test_label_reader_proxy_routes_read_through_the_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, _, reader, _ = _service()
    sentinel = object()
    routed: list[Any] = []

    def _read(image: Any) -> Any:
        routed.append(image)
        return sentinel

    monkeypatch.setattr(service, "read_crop_labels", _read)

    proxy = service.ocr_label_reader.get_label_reader()
    image = object()
    assert proxy.read(image) is sentinel
    assert routed == [image]
    assert reader.reads == []


def test_label_reader_proxy_reads_and_counts() -> None:
    service, _, reader, label_reader_module = _service()
    image = object()

    proxy = service.ocr_label_reader.get_label_reader()
    reads = proxy.read(image)

    assert reads == [("1a", 0.99, (1, 2, 3, 4), True)]
    assert reader.reads == [image]
    assert label_reader_module.get_calls == 1
    # get_label_reader() + read() are both model calls on the reader capability.
    assert service.call_counts == {"ocr_label_reader": 2}


def test_label_reader_proxy_delegates_other_members() -> None:
    service, _, reader, _ = _service()
    proxy = service.ocr_label_reader.get_label_reader()

    assert proxy.engine_name == "onnx"
    assert proxy.mode == "inprocess"
    assert proxy.is_available() is True
    proxy.unload()
    assert reader.unloaded is True
    # Only get_label_reader() was a counted call; delegation is transparent.
    assert service.call_counts == {"ocr_label_reader": 1}


def test_label_reader_proxy_is_cached_across_calls() -> None:
    service, _, _, label_reader_module = _service()

    first = service.ocr_label_reader.get_label_reader()
    second = service.ocr_label_reader.get_label_reader()

    assert first is second
    assert label_reader_module.get_calls == 1
    assert service.call_counts == {"ocr_label_reader": 2}


# -- Batching scheduler ------------------------------------------------------

_MISSING = object()


class _NoopBackend:
    """A backend double for capabilities a batching test does not exercise."""

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)

        def _call(*args: Any, **kwargs: Any) -> Any:
            return None

        return _call


class _ScriptedMolParser:
    """MolParser double: both entry points record, one image may fail."""

    def __init__(self) -> None:
        self.single_calls: list[Any] = []
        self.batch_calls: list[list[Any]] = []
        self.bad: Any = _MISSING
        self.gate: threading.Event | None = None
        self.entered = threading.Event()

    def _before(self) -> None:
        self.entered.set()
        if self.gate is not None:
            assert self.gate.wait(5)

    def predict(self, image: Any) -> Any:
        self.single_calls.append(image)
        self._before()
        if image is self.bad:
            raise ValueError("bad crop")
        return {"kind": "single", "image": image}

    def predict_batch(self, images: list[Any]) -> list[Any]:
        self.batch_calls.append(list(images))
        self._before()
        if any(image is self.bad for image in images):
            raise ValueError("batch boom")
        return [{"kind": "batch", "image": image} for image in images]


class _ScriptedMoldet:
    """MolDet double: the single and batch methods accept different kwargs."""

    def __init__(self) -> None:
        self.single_calls: list[tuple[Any, dict[str, Any]]] = []
        self.batch_calls: list[tuple[list[Any], dict[str, Any]]] = []

    def detect_molecules(self, image: Any, **kwargs: Any) -> Any:
        self.single_calls.append((image, kwargs))
        return {"kind": "single", "image": image}

    def detect_molecules_batch(self, images: list[Any], **kwargs: Any) -> list[Any]:
        self.batch_calls.append((list(images), kwargs))
        return [{"kind": "batch", "image": image} for image in images]


def _batching_service(
    *,
    molparser: Any | None = None,
    moldet: Any | None = None,
    max_batch_size: int = 8,
    max_wait_ms: int = 100,
    max_inflight_items: int = 512,
    enabled: bool = True,
) -> InferenceService:
    noop = _NoopBackend()
    return InferenceService(
        moldet=moldet or noop,
        molparser=molparser or noop,
        hiro_layout=noop,
        ocr_page_text=noop,
        ocr_crop_labels=noop,
        ocr_label_reader=noop,
        designation_reader=noop,
        config=InferenceConfig(
            enabled=enabled,
            max_batch_size=max_batch_size,
            max_wait_ms=max_wait_ms,
            max_inflight_items=max_inflight_items,
        ),
    )


def _run_concurrently(
    calls: list[Any],
) -> list[Any]:
    """Run zero-argument *calls* behind a barrier and return their outcomes."""
    outcomes: list[Any] = [None] * len(calls)
    barrier = threading.Barrier(len(calls) + 1)

    def _run(index: int, call: Any) -> None:
        barrier.wait()
        try:
            outcomes[index] = ("ok", call())
        except Exception as exc:  # noqa: BLE001 - the outcome is the assertion
            outcomes[index] = ("error", exc)

    threads = [
        threading.Thread(target=_run, args=(index, call))
        for index, call in enumerate(calls)
    ]
    for thread in threads:
        thread.start()
    barrier.wait()
    for thread in threads:
        thread.join(10)
    assert all(not thread.is_alive() for thread in threads)
    return outcomes


def test_two_concurrent_requests_coalesce_into_one_batch() -> None:
    parser = _ScriptedMolParser()
    service = _batching_service(molparser=parser, max_wait_ms=150)
    images = (object(), object())
    try:
        outcomes = _run_concurrently(
            [
                lambda index=index: service.molparser.predict(images[index])
                for index in range(2)
            ]
        )
    finally:
        service.shutdown()

    assert [kind for kind, _value in outcomes] == ["ok", "ok"]
    assert len(parser.batch_calls) == 1
    assert set(parser.batch_calls[0]) == set(images)
    assert parser.single_calls == []
    for index, (_kind, value) in enumerate(outcomes):
        assert value["kind"] == "batch"
        assert value["image"] is images[index]


def test_a_full_batch_fires_before_max_wait() -> None:
    parser = _ScriptedMolParser()
    service = _batching_service(molparser=parser, max_batch_size=2, max_wait_ms=1000)
    images = (object(), object())
    started = time.monotonic()
    try:
        outcomes = _run_concurrently(
            [
                lambda index=index: service.molparser.predict(images[index])
                for index in range(2)
            ]
        )
    finally:
        service.shutdown()
    elapsed = time.monotonic() - started

    assert [kind for kind, _value in outcomes] == ["ok", "ok"]
    assert elapsed < 0.5
    assert len(parser.batch_calls) == 1
    assert len(parser.batch_calls[0]) == 2


def test_a_partial_batch_waits_max_wait_then_uses_the_single_method() -> None:
    parser = _ScriptedMolParser()
    service = _batching_service(molparser=parser, max_wait_ms=80)
    image = object()
    try:
        started = time.monotonic()
        result = service.molparser.predict(image)
        elapsed = time.monotonic() - started

        assert elapsed >= 0.05
        assert result["kind"] == "single"
        assert result["image"] is image
        assert parser.single_calls == [image]
        assert parser.batch_calls == []

        metrics = service.metrics()["molparser"]
        assert metrics["batches"] == 1
        assert metrics["batch_sizes"] == [1]
        assert metrics["submitted_items"] == 1
        assert metrics["wait_ms_max"] >= 50
        assert metrics["failures"] == 0
    finally:
        service.shutdown()


def test_a_full_queue_blocks_producers_and_recovers() -> None:
    parser = _ScriptedMolParser()
    parser.gate = threading.Event()
    service = _batching_service(
        molparser=parser,
        max_batch_size=8,
        max_wait_ms=10,
        max_inflight_items=2,
    )
    third = object()
    first_results: list[Any] = []
    second_results: list[Any] = []

    def _first() -> None:
        first_results.append(service.molparser.predict_batch([object(), object()]))

    def _second() -> None:
        second_results.append(service.molparser.predict(third))

    first = threading.Thread(target=_first)
    second = threading.Thread(target=_second)
    try:
        first.start()
        assert parser.entered.wait(2)
        second.start()
        time.sleep(0.15)
        assert second.is_alive(), "producer was not blocked by the bounded queue"

        parser.gate.set()
        first.join(5)
        second.join(5)
        assert not first.is_alive()
        assert not second.is_alive()
    finally:
        parser.gate.set()
        service.shutdown()

    assert len(first_results) == 1
    assert len(first_results[0]) == 2
    assert second_results == [{"kind": "single", "image": third}]


def test_cancelling_a_job_drops_its_queued_inference_request() -> None:
    parser = _ScriptedMolParser()
    parser.gate = threading.Event()
    service = _batching_service(
        molparser=parser,
        max_batch_size=8,
        max_wait_ms=10,
        max_inflight_items=8,
    )
    first_results: list[Any] = []
    second_outcome: list[Any] = []

    def _first() -> None:
        first_results.append(service.molparser.predict_batch([object(), object()]))

    def _second() -> None:
        token = service.bind_job("job-cancel")
        try:
            second_outcome.append(("ok", service.molparser.predict(object())))
        except Exception as exc:  # noqa: BLE001 - the outcome is the assertion
            second_outcome.append(("error", exc))
        finally:
            service.release_job(token)

    first = threading.Thread(target=_first)
    second = threading.Thread(target=_second)
    try:
        first.start()
        assert parser.entered.wait(2)
        second.start()
        deadline = time.monotonic() + 2
        while (
            service.metrics()["molparser"]["queued_items"] < 1
            and time.monotonic() < deadline
        ):
            time.sleep(0.01)
        cancelled = service.cancel_job("job-cancel")
        second.join(5)
        assert cancelled == 1
        assert not second.is_alive()
    finally:
        parser.gate.set()
        first.join(5)
        service.shutdown()

    assert len(first_results) == 1
    assert second_outcome[0][0] == "error"
    assert isinstance(second_outcome[0][1], InferenceCancelledError)


def test_a_failing_batch_isolates_the_error_to_its_own_request() -> None:
    parser = _ScriptedMolParser()
    bad = object()
    good = object()
    parser.bad = bad
    service = _batching_service(molparser=parser, max_wait_ms=150)
    try:
        outcomes = _run_concurrently(
            [
                lambda: service.molparser.predict(good),
                lambda: service.molparser.predict(bad),
            ]
        )
    finally:
        service.shutdown()

    assert len(parser.batch_calls) == 1
    assert set(parser.batch_calls[0]) == {good, bad}
    kinds = [kind for kind, _value in outcomes]
    assert kinds == ["ok", "error"]
    assert outcomes[0][1]["image"] is good
    assert isinstance(outcomes[1][1], ValueError)


def test_a_moldet_batch_of_one_calls_the_single_method() -> None:
    moldet = _ScriptedMoldet()
    service = _batching_service(moldet=moldet, max_wait_ms=20)
    image = object()
    try:
        results = service.moldet.detect_molecules_batch([image], max_per_call=4)
    finally:
        service.shutdown()

    assert results == [{"kind": "single", "image": image}]
    assert moldet.batch_calls == []
    # ``max_per_call`` is a batch-only argument; the single method must not see it.
    assert moldet.single_calls == [(image, {})]


def test_disabled_batching_delegates_on_the_calling_thread() -> None:
    parser = _ScriptedMolParser()
    service = _batching_service(molparser=parser, max_wait_ms=1000, enabled=False)
    image = object()
    try:
        result = service.molparser.predict(image)
        assert service.metrics()["enabled"] is False
    finally:
        service.shutdown()

    assert result["kind"] == "single"
    assert parser.single_calls == [image]
    assert parser.batch_calls == []
