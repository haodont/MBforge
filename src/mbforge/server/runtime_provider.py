"""Concrete runtime capability composition."""

# Tests:
#   tests/conftest.py
#   tests/unit/test_runtime_provider.py

from __future__ import annotations

import importlib

from mbforge.foundation import config as app_config
from mbforge.foundation.inference import hiro_layout, moldet_v2_ft, table_ocr
from mbforge.foundation.inference.ocr import crop_labels as ocr_crop_labels
from mbforge.foundation.inference.ocr import designation_decode
from mbforge.foundation.inference.ocr import label_reader as ocr_label_reader
from mbforge.foundation.inference.ocr import page_text as ocr_page_text
from mbforge.foundation.inference.service import InferenceService
from mbforge.server import (
    models,
    process,
    resource_manager,
)
from mbforge.server.ingest import queue as ingest_queue
from mbforge.server.ingest import worker as ingest_worker
from mbforge.service.ports.runtime import RuntimeProvider


class _DynamicModule:
    """Resolve a package module lazily so test and plugin substitutions work.

    The module is re-resolved on every attribute access instead of cached:
    tests (and plugin reloads) replace the package attribute, and a cached
    module would keep routing to the old backend.
    """

    def __init__(self, package: str, attribute: str) -> None:
        self._package = package
        self._attribute = attribute

    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)
        package = importlib.import_module(self._package)
        return getattr(getattr(package, self._attribute), name)


def create_runtime_provider() -> RuntimeProvider:
    """Build the lazily-used model, OCR reader and process capabilities.

    The chat provider is not part of this runtime: the Python agent owns its own
    ``foundation/llm`` client and shares only the capability registry.
    """
    # The inference backends live in ``foundation`` and must not import
    # ``server``; install the concrete resource manager into their seam here.
    from mbforge.foundation.inference import assets

    assets.configure_resource_resolver(resource_manager.ResourceManager)
    assets.configure_model_status_sink(models.ensure)

    molparser = _DynamicModule("mbforge.foundation.inference", "molparser")

    # One process-wide facade owns the model backends; the runtime exposes its
    # counted proxies so pipeline threads never call the backends directly.
    inference = InferenceService(
        moldet=moldet_v2_ft,
        molparser=molparser,
        hiro_layout=hiro_layout,
        ocr_page_text=ocr_page_text,
        ocr_crop_labels=ocr_crop_labels,
        ocr_label_reader=ocr_label_reader,
        designation_reader=designation_decode,
        config=app_config.load_global_config().inference,
    )

    # Table recognition reads cell text and rebuilds rows itself; route both
    # internal OCR calls back through the facade so they stay counted and
    # serialized instead of bypassing the service.
    table_ocr.configure_page_text_ocr(
        lines=inference.read_page_text_lines,
        cell_images=inference.read_page_text_cell_images,
    )

    return RuntimeProvider(
        resource_manager=resource_manager.ResourceManager,
        model_status=models,
        models=models,
        molparser=inference.molparser,
        moldet=inference.moldet,
        hiro_layout=inference.hiro_layout,
        ocr_crop_labels=inference.ocr_crop_labels,
        ocr_label_reader=inference.ocr_label_reader,
        ocr_page_text=inference.ocr_page_text,
        process=process,
        ingest_queue=ingest_queue,
        ingest_worker=ingest_worker,
        inference=inference,
    )


__all__ = ["create_runtime_provider"]
