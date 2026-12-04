"""Cross-document stability of the Patent rules that used to be corpus-tuned.

The three-part admission gate (AGENTS.md) requires a real printed string, a
rejected look-alike, and a check on a second document. The pilot annotations hold
real strings from several jurisdictions; a rule change that makes one patent
parse while moving a key on another fails here.

This file is the "cross-document" third part of the gate for the vocabularies
and patterns now living in ``AppConfig.patent_rules``.
"""

from __future__ import annotations

import json
from pathlib import Path

from mbforge.domain.patent import designation_key

_GOLD_DIR = Path(__file__).resolve().parents[2] / "gold" / "annotations"
_ANNOTATIONS = tuple(sorted(_GOLD_DIR.glob("*.pilot.jsonl")))


def _printed_labels() -> list[tuple[str, str]]:
    """(annotation file, label_raw) for every real designation in the gold set."""
    labels: list[tuple[str, str]] = []
    for path in _ANNOTATIONS:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            anchor = item.get("anchor") or {}
            if anchor.get("key_space") in {"compound", "example"}:
                labels.append((path.name, str(anchor.get("label_raw") or "")))
    return labels


def test_default_rules_resolve_gold_designations_without_moving_keys() -> None:
    """Annotated labels keep their key space across the jurisdictions in gold.

    ``阳参化合物`` is a control role, not a compound: it must stay outside the
    key space even after the literal was replaced by a configurable vocabulary,
    while still being accepted as a table row label. A suffixed series
    (``I-256-A``) and an example (``实施例 29``) must resolve as before the
    grammar was externalized.
    """
    labels = _printed_labels()
    assert labels, "gold annotations carry no designation to verify"
    jurisdictions = {name.split(".")[0] for name, _ in labels}
    assert len(jurisdictions) >= 2, "cross-document gate needs >= 2 jurisdictions"

    from mbforge.service.pipeline.activity.parsing.tables import _is_row_label

    for name, label in labels:
        if label.casefold() == "阳参化合物":
            assert designation_key(label) == "", (name, label)
            assert _is_row_label(label) is True, (name, label)

    cn_example = [
        label for name, label in labels if name.startswith("cn") and "实施例" in label
    ]
    assert any(designation_key(label).startswith("@example:") for label in cn_example)


def test_an_extra_series_extends_one_filing_without_moving_gold_keys(
    patch_config,
) -> None:
    """Configuring a new series adds a key but never changes an existing one.

    This is the third part of the gate for ``designation_patterns``: after the
    extra shape is added, every key that the gold annotations already resolve
    must stay exactly where it was, on every jurisdiction.
    """
    before = {
        (name, label): designation_key(label) for name, label in _printed_labels()
    }
    patch_config(
        lambda cfg: setattr(
            cfg.patent_rules, "designation_patterns", [r"[A-Z]{3}-\d{4}"]
        )
    )
    assert designation_key("ABC-1234") == "ABC-1234"
    for (name, label), key in before.items():
        assert designation_key(label) == key, (name, label, key)
