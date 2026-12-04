"""MBForge global configuration — single JSON file with Pydantic schema.

Loads, validates, and persists application settings from
``<GLOBAL_APP_DIR>/settings.json``. Python-owned runtime configuration flows
through ``AppConfig``; ``llm_profiles`` is the saved model list and the legacy
``llm`` mapping mirrors the active profile for older readers. Direct
``os.environ`` reads are limited to pure runtime toggles such as
``MBFORGE_FORCE_CPU``.
"""

from __future__ import annotations

import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from mbforge.foundation.files import load_json, save_json
from mbforge.foundation.logger import get_logger
from mbforge.foundation.paths import GLOBAL_APP_DIR, GLOBAL_SETTINGS_PATH

logger = get_logger(__name__)


class MoldetConfig(BaseModel):
    """Molecule detection (MolDetv2 + MolParser-Mobile-V2) settings."""

    model_config = ConfigDict(extra="ignore")

    device: str = "auto"
    molparser_dir: str = ""
    #: Page render DPI for the molecule pass. 200 is the measured optimum, and the
    #: measurement is a warning rather than a tuning knob: raising it to 300 read
    #: compound numbers for 32% of boxes instead of 20%, but produced 31 labels
    #: shared by two or more *different* structures (0 of the 31 pairs shared a
    #: molecular formula). At 300 DPI the OCR window reaches into the neighbouring
    #: structure's printed number, so a structure inherits a label that belongs to
    #: the drawing beside it. That is worse than a missing label: association
    #: reports ``molecule_candidate_ambiguous`` and attribution fell from 58% to 0.
    #: A higher-resolution render needs a spatially resolved label-to-structure
    #: assignment before it can be used; see docs/plan-activity-extraction.md.
    detection_dpi: float = 200.0
    detection_batch_size: int = 0
    # MolParser crops per inference batch; clamped to [1, 64] by the extractor.
    # 64 is the measured ceiling of the extractor's clamp and the fastest
    # setting: the recognizer resizes every crop to a fixed 224x224, so its
    # cost is per-crop and only amortizes with batch size. Measured on a
    # 23-page patent (63 crops, RTX 3070 Ti): 16 -> 10.8s, 32 -> 8.2s,
    # 64 -> 6.6s for the molecule pass, with byte-identical SMILES.
    molparser_batch_size: int = 64
    # Crop-label OCR worker threads (0 disables the dedicated pool fallback to
    # in-thread OCR). Used to run RapidOCR off the critical MolParser-feed path
    # so the GPU is not starved by serial CPU label reads; clamped to [0, 8].
    # Applies to the onnxruntime engine's parallel pool; the torch engine is
    # single-threaded by design (forced to 1 worker regardless).
    ocr_workers: int = 4
    # Crop-label OCR inference engine: "torch" (default; rapidocr v3 TORCH on
    # CUDA — measured ~128ms/img vs ~495ms CPU onnx on real 9.5k-px offcuts) or
    # "onnx" (rapidocr_onnxruntime, CPU fallback for no-GPU / CI).
    ocr_engine: str = "torch"
    # Auto-fall back to the onnxruntime CPU backend when the torch engine is
    # unavailable (no CUDA / missing torch). When False, an unavailable torch
    # engine yields a silent empty OCR (labels are enrichment only); "onnx"
    # never falls forward to torch.
    ocr_engine_fallback: bool = True
    # Crop-label OCR deployment: "inprocess" (default; engine lives in the
    # MBForge process / its OCR pool) or "daemon" (spawns and keeps a long-lived
    # background OCR process so model warm-up is paid once and torch can sit on
    # a dedicated GPU out of MolDet/MolParser's way).
    ocr_mode: str = "inprocess"
    # Daemon-mode address: host/port the background OCR service listens on and
    # CUDA device (torch engine) it binds. Defaults mirror the CLI.
    ocr_daemon_host: str = "127.0.0.1"
    ocr_daemon_port: int = 18799
    ocr_daemon_device: int = 0
    text_page_char_threshold: int = 500
    max_pages_per_doc: int | None = None


class LayoutConfig(BaseModel):
    """Page layout region detection settings for the Extract branch.

    Page text and layout come exclusively from the local Hiro-Layout producer:
    the detector's own labels (``chem`` / ``figcx`` / ``eqn`` …) plus a
    column-aware reading order, with region text read locally by RapidOCR.
    There is no cloud OCR provider to switch to, so the branch needs
    ``onnxruntime-gpu`` and the locally downloaded model weights.
    """

    model_config = ConfigDict(extra="ignore")

    conf_threshold: float = 0.4
    #: Table crops are re-rendered from the PDF at this DPI for OCR. Layout
    #: detection and every region bbox stay at the contract 144 DPI; only the
    #: pixels handed to the table reader change, because a 6-8 pt patent cell
    #: is only ~10-20 px tall at 144 DPI. 300 is the measured working point;
    #: values at or below the layout render DPI fall back to that render.
    table_ocr_dpi: float = Field(default=300.0, ge=72.0, le=600.0)
    #: Run MolDet on the same page render so the cross-model rules can type a
    #: figure region that is really one molecule, and keep a figure holding
    #: several molecules as a container. Without it the layout path emits
    #: geometry only and molecule recognition stays the molecule pass' job.
    cross_model: bool = True
    max_pages_per_doc: int | None = None


class IngestConfig(BaseModel):
    """Document ingestion queue / pipeline behavior settings."""

    model_config = ConfigDict(extra="ignore")

    auto_enqueue_on_import: bool = True
    default_priority: int = 0
    stage_timeout_seconds: dict[str, int] = Field(default_factory=dict)
    max_retries: int = 1
    max_concurrency: int = Field(
        default=4,
        ge=1,
        le=8,
        description=(
            "同时运行的 pipeline 任务数(每库)。模型每进程只加载一次并被各任务复用。"
        ),
    )


class InferenceConfig(BaseModel):
    """Process-wide inference facade scheduling settings.

    The facade coalesces MolDet / MolParser calls across pipeline threads. A
    collected batch fires as soon as it is full; a partial batch waits at most
    ``max_wait_ms`` so cross-document batching never adds a visible tail.
    ``max_inflight_items`` bounds resident page/crop bitmaps: once that many
    items are queued or executing, producers block instead of growing memory.
    ``max_batch_size`` is the MolDet ceiling; MolParser additionally clamps it
    to its recognizer's 64-crop ceiling.
    """

    model_config = ConfigDict(extra="ignore")

    enabled: bool = True
    max_batch_size: int = Field(default=64, ge=1)
    max_wait_ms: int = Field(default=10, ge=0)
    max_inflight_items: int = Field(default=512, ge=1)
    #: Score recognitions with the optional local confidence head when present.
    confidence_head: bool = True


class PatentRulesConfig(BaseModel):
    """Tunable vocabularies and thresholds for the deterministic Patent rules.

    Every default here is the previously hard-coded value, so an untouched
    configuration parses documents byte-for-byte as before. The point of the
    section is to make corpus-tuned constants *visible and replaceable*: a new
    patent series, control label or target spelling is a settings edit plus a
    regression test, not a source change to a parser.

    ``positive_control_labels`` names the semantic role "measured reference
    control", never a compound identity. A reading on one of these rows stays
    unresolved on purpose — the rules do not invent a molecule for it.
    """

    model_config = ConfigDict(extra="ignore")

    positive_control_labels: list[str] = Field(
        default_factory=lambda: [
            "阳参化合物",  # CN120943813A p95 — legacy print, kept for compatibility
            "阳性对照",
            "阳性对照化合物",
            "阳性对照药",
            "阳性对照物",
            "阳性药",
            "对照化合物",
            "reference control",
            "reference compound",
            "positive control",
            "positive control compound",
        ]
    )
    #: Targets whose names carry no digit (``EGFR``, ``PD-L1``). The generic
    #: receptor-token pattern requires a digit to avoid reading ``Assay`` or
    #: ``Example`` as a target; these are the explicit, reviewable exceptions.
    assay_target_tokens: list[str] = Field(
        default_factory=lambda: [
            "EGFR",
            "HER2",
            "HER3",
            "PD-L1",
            "PD-1",
            "ALK",
            "BRAF",
            "KRAS",
            "MET",
            "RET",
            "ROS1",
            "BRCA1",
            "BRCA2",
            "PARP",
            "CDK4",
            "CDK6",
            "JAK1",
            "JAK2",
            "STAT3",
            "mTOR",
        ]
    )
    #: Maximum length of an assay-heading line (sections.match_assay_heading).
    assay_heading_max_chars: int = 45
    #: Maximum length of a table cell that can be a compound designation
    #: (tables._is_row_label and the CJK designation shape).
    row_label_max_chars: int = 32
    #: Qualitative-bin description length and the distance after an endpoint
    #: within which its bound may still be printed (normalization).
    grade_max_description_chars: int = 40
    grade_bound_window: int = 24
    #: Mass agreement tolerance for printed-MS structure checks, in daltons.
    mass_tolerance_da: float = 0.6
    #: Scale at which a mismatched drawing is re-rendered and re-read.
    reprint_scale: float = 2.0
    #: How far above a characterization line its step heading may sit.
    characterization_heading_lookback: int = 24
    #: Additional compound-designation token shapes, as regular expressions.
    #: A new filing's series code is added here (with a regression case) rather
    #: than by editing ``domain.patent``'s built-in grammar. Built-in shapes are
    #: always tried first and the extra patterns only extend them, so no
    #: existing key can move. Patterns are matched case-sensitively via
    #: ``fullmatch`` on the NFKC-cleaned token.
    designation_patterns: list[str] = Field(default_factory=list)
    #: Prefixes that turn a code-shaped token into a measurement or a unit
    #: (``IC50``, ``EC50`` …) instead of a compound. Extends the built-in blocklist.
    designation_not_a_code: list[str] = Field(default_factory=list)


class LlmProfileConfig(BaseModel):
    """One saved OpenAI-compatible chat endpoint.

    ``llm`` remains the legacy single-endpoint mapping and mirrors the active
    profile, so an older settings file (or a direct ``llm`` edit) still works.
    The profile list is the source of truth once it exists.
    """

    model_config = ConfigDict(extra="ignore")

    id: str
    name: str = ""
    provider: str = "openai_compatible"
    model: str = ""
    base_url: str = ""
    api_key: str = ""
    temperature: float = 0.7
    top_p: float = 1.0
    max_tokens: int | None = None
    request_timeout: float = 60.0
    context_window: int = 128_000


#: Fields copied both ways between a profile and the legacy ``llm`` mapping.
LLM_PROFILE_FIELDS = (
    "provider",
    "model",
    "base_url",
    "api_key",
    "temperature",
    "top_p",
    "max_tokens",
    "request_timeout",
    "context_window",
)


class AppConfig(BaseModel):
    """全局应用配置 — 唯一 schema."""

    model_config = ConfigDict(extra="ignore")

    # Chat endpoint consumed and validated by the Python agent (foundation/llm).
    llm: dict[str, Any] = Field(default_factory=dict)
    # Frontend-managed model profiles; llm mirrors the active one.
    llm_profiles: list[LlmProfileConfig] = Field(default_factory=list)
    llm_active_id: str | None = None
    model_cache_dir: str = ""
    library_root: str | None = Field(
        default=None, description="Unified library data directory"
    )
    moldet: MoldetConfig = Field(default_factory=MoldetConfig)
    layout: LayoutConfig = Field(default_factory=LayoutConfig)
    ingest: IngestConfig = Field(default_factory=IngestConfig)
    inference: InferenceConfig = Field(default_factory=InferenceConfig)
    patent_rules: PatentRulesConfig = Field(default_factory=PatentRulesConfig)


# 历史文件名（用于一次性迁移）
_SETTINGS_PATH = GLOBAL_SETTINGS_PATH


def _canonicalize_configured_root(cfg: AppConfig) -> AppConfig:
    """Persist ``library_root`` as one absolute, normalized path."""
    if not cfg.library_root:
        return cfg
    normalized = str(Path(cfg.library_root).expanduser().resolve())
    if normalized == cfg.library_root:
        return cfg
    return cfg.model_copy(update={"library_root": normalized})


def profile_mapping(profile: LlmProfileConfig) -> dict[str, Any]:
    """The legacy ``llm`` mapping for one profile."""
    return {field: getattr(profile, field) for field in LLM_PROFILE_FIELDS}


def active_llm_profile(config: AppConfig) -> LlmProfileConfig | None:
    """The selected profile, falling back to the first one."""
    if not config.llm_profiles:
        return None
    for profile in config.llm_profiles:
        if profile.id == config.llm_active_id:
            return profile
    return config.llm_profiles[0]


def _normalize_llm_profiles(config: AppConfig) -> bool:
    """Migrate legacy ``llm`` and keep ``llm`` mirroring the active profile."""
    changed = False
    if not config.llm_profiles:
        raw = dict(config.llm or {})
        if raw.get("model") or raw.get("base_url"):
            fields = {field: raw[field] for field in LLM_PROFILE_FIELDS if field in raw}
            try:
                config.llm_profiles = [
                    LlmProfileConfig(
                        id="default",
                        name=str(raw.get("name") or raw.get("model") or "Default"),
                        **fields,
                    )
                ]
            except Exception as exc:  # noqa: BLE001 - a malformed legacy llm must not erase settings
                logger.warning("Could not migrate settings.llm to a profile: %s", exc)
                return False
            config.llm_active_id = config.llm_profiles[0].id
            changed = True

    if not config.llm_profiles:
        return changed

    ids = {profile.id for profile in config.llm_profiles}
    if not config.llm_active_id or config.llm_active_id not in ids:
        config.llm_active_id = config.llm_profiles[0].id
        changed = True

    active = active_llm_profile(config)
    if active is not None:
        mirror = {**dict(config.llm or {}), **profile_mapping(active)}
        if config.llm != mirror:
            config.llm = mirror
            changed = True
    return changed


@lru_cache(maxsize=1)
def load_global_config() -> AppConfig:
    """读取 settings.json;缺失/损坏时使用并持久化 schema 默认值."""
    if _SETTINGS_PATH.exists():
        data = load_json(_SETTINGS_PATH)
        if data is not None:
            try:
                cfg = AppConfig.model_validate(data)
                changed = False
                # 未设置 library_root 时默认指向统一应用目录
                if cfg.library_root is None or cfg.library_root == "":
                    cfg.library_root = str(GLOBAL_APP_DIR)
                    changed = True
                else:
                    normalized = _canonicalize_configured_root(cfg)
                    if normalized.library_root != cfg.library_root:
                        cfg = normalized
                        changed = True
                if _normalize_llm_profiles(cfg):
                    changed = True
                if changed:
                    save_global_config(cfg)
                return cfg
            except Exception as exc:  # noqa: BLE001 — corrupt file, fall through to defaults
                logger.warning(
                    "settings.json corrupt or invalid, using defaults: %s", exc
                )
    cfg = AppConfig()
    cfg.library_root = str(GLOBAL_APP_DIR)
    save_global_config(cfg)
    return cfg


def load_patent_rules() -> PatentRulesConfig:
    """Patent rule vocabularies/thresholds, falling back to schema defaults.

    The pipeline rules are pure functions called on every table cell, so this
    accessor must never fail on a missing/corrupt settings file: the defaults
    are byte-for-byte the values that used to be hard-coded in the rules.
    """
    try:
        return load_global_config().patent_rules
    except Exception:  # noqa: BLE001 - rule defaults keep the parser deterministic
        return PatentRulesConfig()


def save_global_config(config: AppConfig) -> None:
    """持久化并清空 lru_cache."""
    load_global_config.cache_clear()
    save_json(_SETTINGS_PATH, config.model_dump())


_REDACTED_SENTINEL = "***"


def _strip_redacted_markers(
    partial: dict[str, Any], base: dict[str, Any]
) -> dict[str, Any]:
    """Recursively replace "***" leaves in `partial` with the corresponding
    value from `base`. Lets clients roundtrip a redacted GET payload
    back through PUT without overwriting the real secret on disk.
    """
    out: dict[str, Any] = {}
    for k, v in partial.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            out[k] = _strip_redacted_markers(v, base[k])
        elif v == _REDACTED_SENTINEL and k in base:
            out[k] = base[k]
        else:
            out[k] = v
    return out


_CONFIG_LOCK = threading.RLock()


def update_settings(partial: dict[str, Any]) -> AppConfig:
    """Deep-merge `partial` 到当前配置 → 校验 → 持久化.

    Returns 新 AppConfig.输入不合法时抛 pydantic.ValidationError.

    字符串值等于 ``"***"`` 的叶子会被替换为磁盘上现有的值,这样经过
    ``_redact_secrets`` 的 GET 响应再原样 PUT 回来不会清掉真实密钥.
    """
    with _CONFIG_LOCK:
        current = load_global_config().model_dump()
        safe_partial = _strip_redacted_markers(partial, current)

        def _deep_merge(
            base: dict[str, Any], override: dict[str, Any]
        ) -> dict[str, Any]:
            for k, v in override.items():
                if k in base and isinstance(base[k], dict) and isinstance(v, dict):
                    _deep_merge(base[k], v)
                else:
                    base[k] = v
            return base

        _deep_merge(current, safe_partial)
        new_cfg = AppConfig.model_validate(current)

        # A direct ``llm`` edit keeps working: apply it to the active profile.
        if "llm" in safe_partial and new_cfg.llm_profiles:
            active = active_llm_profile(new_cfg)
            if active is not None:
                updates = {
                    field: new_cfg.llm[field]
                    for field in LLM_PROFILE_FIELDS
                    if field in new_cfg.llm
                }
                replacement = active.model_copy(update=updates)
                new_cfg.llm_profiles = [
                    replacement if profile.id == active.id else profile
                    for profile in new_cfg.llm_profiles
                ]

        _normalize_llm_profiles(new_cfg)
        new_cfg = _canonicalize_configured_root(new_cfg)
        save_global_config(new_cfg)
        return new_cfg


def reset_config_cache() -> None:
    """测试辅助:清空 lru_cache."""
    load_global_config.cache_clear()
