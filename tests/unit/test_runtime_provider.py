"""Runtime provider composition contract.

The runtime provider resolves several capabilities by attribute on lazily
imported modules. A capability whose module was never bound on its package
raises ``AttributeError`` at *call* time, which every enrichment call site
swallows — so the feature degrades to a silent no-op instead of failing loudly.
The table OCR module is bound on the package for the same reason.
"""

from __future__ import annotations

from dataclasses import fields

from mbforge.foundation.inference.service import InferenceService
from mbforge.server.runtime_provider import create_runtime_provider
from mbforge.service.ports.runtime import RuntimeProvider

#: Capability -> the callable the pipeline actually invokes on it.
_PIPELINE_CALLABLES = {
    "hiro_layout": "detect_regions",
    "ocr_page_text": "read_text_in_boxes",
    "moldet": "detect_molecules",
    "molparser": "predict",
}


def test_pipeline_capabilities_expose_their_entry_point() -> None:
    """Each capability the pipeline calls must expose that callable."""
    provider = create_runtime_provider()

    for capability, callable_name in _PIPELINE_CALLABLES.items():
        resolved = getattr(provider, capability)
        entry_point = getattr(resolved, callable_name, None)
        assert callable(entry_point), (
            f"runtime capability {capability!r} has no {callable_name}()"
        )


def test_provider_exposes_the_inference_facade_proxies() -> None:
    """Capabilities must come from the facade, not the raw backend modules."""
    provider = create_runtime_provider()

    assert isinstance(provider.inference, InferenceService)
    for capability in _PIPELINE_CALLABLES:
        exposed = getattr(provider, capability)
        facade = getattr(provider.inference, capability)
        assert exposed is facade


def test_inference_field_defaults_to_none_for_existing_constructors() -> None:
    """The optional facade keeps every pre-existing RuntimeProvider call valid."""
    inference_field = next(
        field for field in fields(RuntimeProvider) if field.name == "inference"
    )
    assert inference_field.default is None


def test_inference_config_defaults_match_the_facade_contract() -> None:
    """The scheduling defaults the facade documents must be the schema defaults."""
    from mbforge.foundation.config import AppConfig

    inference = AppConfig().inference
    assert inference.enabled is True
    assert inference.max_batch_size == 64
    assert inference.max_wait_ms == 10
    assert inference.max_inflight_items == 512


def test_runtime_provider_builds_the_facade_from_settings(
    monkeypatch,
) -> None:
    """A settings edit reaches the process-wide facade without code changes."""
    from mbforge.foundation import config as app_config
    from mbforge.foundation.config import AppConfig

    settings = AppConfig()
    settings.inference.max_batch_size = 7
    settings.inference.max_wait_ms = 3
    monkeypatch.setattr(app_config, "load_global_config", lambda: settings)

    provider = create_runtime_provider()

    assert provider.inference is not None
    assert provider.inference.config.max_batch_size == 7
    assert provider.inference.config.max_wait_ms == 3
    assert provider.inference.designation_reader is not None
