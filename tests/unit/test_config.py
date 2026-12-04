"""Tests for mbforge.foundation.config schema and helpers.

Covers ``AppConfig`` (env isolation, dict deserialization),
``update_settings`` / ``load_global_config`` persistence + normalization, the
retired-settings compatibility window, and the ``***`` sentinel that keeps a
masked credential from overwriting the real one on disk.
"""

from __future__ import annotations

import json

import pytest

from mbforge.foundation.config import (
    AppConfig,
    reset_config_cache,
    update_settings,
)

# Neutral stand-ins for secret-shaped literals: the tests only assert that
# stored values round-trip, so the stubs stay free of credential shapes.
_DISK_VALUE = "disk-value-roundtrip"
_TYPED_VALUE = "typed-value-roundtrip"


@pytest.fixture(autouse=True)
def _clear_config_cache() -> None:
    """Clear the config lru_cache before each test."""
    reset_config_cache()
    yield
    reset_config_cache()


def test_app_config_defaults_ignore_environment_variables(monkeypatch) -> None:
    """Business settings must come from settings.json, never MBFORGE_* env vars."""
    monkeypatch.setenv("MBFORGE_MODEL_CACHE_DIR", "elsewhere")

    assert AppConfig().model_cache_dir == ""


def test_settings_dict_round_trip_deep_merges_and_normalizes(
    monkeypatch, tmp_path
) -> None:
    """Nested dicts override only the named fields and settings.json persists
    normalized values (a non-normalized ``library_root`` is resolved on load)."""
    from mbforge.foundation import config

    # Nested-dict deserialization: untouched fields keep their defaults.
    nested = AppConfig.model_validate(
        {
            "layout": {"conf_threshold": 0.55},
            "moldet": {"detection_dpi": 300.0, "detection_batch_size": 2},
        }
    )
    assert nested.layout.conf_threshold == pytest.approx(0.55)
    assert nested.moldet.detection_dpi == pytest.approx(300.0)
    assert nested.moldet.detection_batch_size == 2
    assert nested.layout.cross_model is True
    assert nested.moldet.device == "auto"

    settings_path = tmp_path / "settings.json"
    monkeypatch.setattr(config, "_SETTINGS_PATH", settings_path)
    monkeypatch.setattr(config, "GLOBAL_APP_DIR", tmp_path)

    initial = AppConfig()
    initial.library_root = str(tmp_path)
    config.save_global_config(initial)

    new_cfg = update_settings(
        {
            "layout": {"conf_threshold": 0.55},
            "moldet": {"device": "cpu"},
        }
    )
    assert new_cfg.layout.conf_threshold == pytest.approx(0.55)
    assert new_cfg.moldet.device == "cpu"
    # Other defaults preserved
    assert new_cfg.layout.cross_model is True
    assert new_cfg.moldet.detection_dpi == pytest.approx(200.0)

    # A non-normalized library_root is normalized and written back on load.
    raw_root = tmp_path / "library" / ".." / "library"
    settings_path.write_text(
        json.dumps({"library_root": str(raw_root)}), encoding="utf-8"
    )
    loaded = config.load_global_config()
    expected = str((tmp_path / "library").resolve())
    assert loaded.library_root == expected
    persisted = json.loads(settings_path.read_text(encoding="utf-8"))
    assert persisted["library_root"] == expected


def test_redacted_roundtrip_preserves_real_secret(monkeypatch, tmp_path) -> None:
    """A ``***`` leaf must not overwrite the real credential on disk, while an
    explicit new value (or an empty one, to clear) still writes through."""
    from mbforge.foundation import config

    settings_path = tmp_path / "settings.json"
    monkeypatch.setattr(config, "_SETTINGS_PATH", settings_path)
    monkeypatch.setattr(config, "GLOBAL_APP_DIR", tmp_path)

    # Seed with a real key on disk.
    initial = AppConfig()
    initial.library_root = str(tmp_path)
    initial = initial.model_copy(update={"llm": {"api_key": _DISK_VALUE}})
    config.save_global_config(initial)

    # A masked value round-trips without clobbering the stored credential.
    new_cfg = update_settings(
        {
            "llm": {"api_key": "***", "model": "gpt-4o"},
        }
    )
    assert new_cfg.llm["api_key"] == _DISK_VALUE, (
        f"*** marker must preserve the disk value, but got {new_cfg.llm['api_key']!r}"
    )
    assert new_cfg.llm["model"] == "gpt-4o"
    # An explicit write (a new key, or empty to clear) still works.
    cleared = update_settings({"llm": {"api_key": ""}})
    assert cleared.llm["api_key"] == ""

    cleared2 = update_settings({"llm": {"api_key": _TYPED_VALUE}})
    assert cleared2.llm["api_key"] == _TYPED_VALUE


def test_app_config_ignores_retired_project_settings() -> None:
    """Existing settings.json files must remain loadable after the cleanup."""
    cfg = AppConfig.model_validate(
        {
            "auto_open_project": True,
            "recent_projects": [{"root": "/tmp/library", "name": "Old library"}],
        }
    )

    assert "auto_open_project" not in cfg.model_dump()
    assert "recent_projects" not in cfg.model_dump()

    unknown = AppConfig(unknown_field="value")
    assert "unknown_field" not in unknown.model_dump()


def test_legacy_llm_migrates_to_one_active_profile(monkeypatch, tmp_path) -> None:
    """The first load turns an old single ``llm`` mapping into a profile and
    keeps the legacy mapping in sync, so both settings shapes name one model."""
    from mbforge.foundation import config

    settings_path = tmp_path / "settings.json"
    monkeypatch.setattr(config, "_SETTINGS_PATH", settings_path)
    monkeypatch.setattr(config, "GLOBAL_APP_DIR", tmp_path)
    settings_path.write_text(
        json.dumps(
            {
                "library_root": str(tmp_path),
                "llm": {
                    "provider": "custom",
                    "model": "model-a",
                    "base_url": "https://example.test/v1/chat/completions",
                    "api_key": _DISK_VALUE,
                },
            }
        ),
        encoding="utf-8",
    )

    cfg = config.load_global_config()
    profile = config.active_llm_profile(cfg)
    assert profile is not None
    assert profile.id == "default"
    assert profile.model == "model-a"
    assert profile.base_url == "https://example.test/v1/chat/completions"
    assert cfg.llm_active_id == "default"
    assert cfg.llm["model"] == "model-a"
    assert cfg.llm["api_key"] == _DISK_VALUE
    from mbforge.foundation.llm import resolve_provider_settings

    assert resolve_provider_settings(cfg).base_url == "https://example.test/v1"

    # A profile-list edit replaces the active pointer and mirrors it into llm.
    from mbforge.foundation.config import LlmProfileConfig

    second = LlmProfileConfig(
        id="second",
        name="Second",
        model="model-b",
        base_url="https://example.test/v1",
        api_key="",
    )
    updated = config.update_settings(
        {
            "llm_profiles": [profile.model_dump(), second.model_dump()],
            "llm_active_id": "second",
        }
    )
    assert updated.llm_active_id == "second"
    assert updated.llm["model"] == "model-b"
