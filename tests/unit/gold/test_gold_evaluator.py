"""Contract tests for the gold activity evaluator.

The evaluator is the release gate: an activity pair is correct only when the
printed anchor, structure, measurement and document all match. These tests pin
the conjunctive boundary and the exhaustive/targeted precision rule.
"""

from __future__ import annotations

from typing import Any

from tests.gold.evaluate import _structure_matches, evaluate_records

SHA = "a" * 64
DOC = "abcdef12"


def _record(
    *,
    page: int = 2,
    label: str = "7",
    smiles: str = "CCO",
    raw: str = "<12 nM",
    value: float | None = 12.0,
    unit: str = "nM",
    identity: str = "connectivity",
    annotation: str = "exhaustive",
    gold_status: str = "present",
) -> dict[str, Any]:
    return {
        "gold_id": f"gold:p{page}:{label}:measured_as",
        "schema_version": 2,
        "doc": {"doc_id": DOC, "sha256": SHA},
        "page_annotation": annotation,
        "anchor": {
            "kind": "table_cell",
            "key_space": "compound",
            "label_raw": f"化合物{label}",
            "label_key": label,
            "page": page,
            "bbox": [10, 10, 100, 30],
            "evidence_id": f"ev-{page}-{label}",
        },
        "subject": {
            "kind": "molecule",
            "smiles": smiles,
            "identity_level": identity,
        },
        "relation_type": "measured_as",
        "measurement": {
            "metric": "IC50",
            "measurement_kind": "quantitative",
            "value": {
                "raw_text": raw,
                "operator": "<",
                "canonical_value": value,
                "canonical_unit": unit,
            },
            "cell": {"page": page, "table_idx": 0, "row_idx": 1, "col_idx": 2},
            "evidence_ids": [f"ev-{page}-value"],
        },
        "gold_status": gold_status,
        "annotation": {"annotator": "A", "version": 1, "created": "2026-12-03"},
    }


def _prediction(**overrides: Any) -> dict[str, Any]:
    record = _record(**overrides)
    for key in ("gold_id", "gold_status", "annotation"):
        record.pop(key, None)
    record["prediction_id"] = "silver:abc"
    record["doc"] = {"doc_id": DOC, "sha256": SHA}
    return record


def test_activity_pair_matches_only_with_anchor_structure_and_value() -> None:
    gold = [_record()]

    exact = evaluate_records(gold, [_prediction()])
    assert exact["tp"] == 1
    assert exact["fp"] == 0
    assert exact["fn"] == 0
    assert exact["precision"] == 1.0
    assert exact["measurement_recall"] == 1.0

    wrong_structure = evaluate_records(gold, [_prediction(smiles="CCN")])
    assert wrong_structure["tp"] == 0
    assert wrong_structure["fn"] == 1
    assert wrong_structure["fp"] == 1
    assert wrong_structure["false_links"] == 1

    wrong_value = evaluate_records(gold, [_prediction(raw="12 nM", value=12.0)])
    assert wrong_value["tp"] == 0
    assert wrong_value["fn"] == 1
    assert wrong_value["fp"] == 1

    wrong_anchor = _prediction()
    wrong_anchor["anchor"]["label_key"] = "8"
    wrong_anchor["anchor"]["page"] = 9
    no_anchor = evaluate_records(gold, [wrong_anchor])
    assert no_anchor["tp"] == 0
    assert no_anchor["fp"] == 0
    assert no_anchor["unjudged"] == 1


def test_unmatched_prediction_is_unjudged_on_a_targeted_page() -> None:
    gold = [_record(page=3, label="7", annotation="targeted")]
    prediction = _prediction(page=3, label="99")

    metrics = evaluate_records(gold, [prediction])
    assert metrics["tp"] == 0
    assert metrics["fp"] == 0
    assert metrics["unjudged"] == 1


def test_connectivity_ignores_stereo_but_exact_stereo_does_not() -> None:
    gold = {
        "kind": "molecule",
        "smiles": "F[C@H](Cl)Br",
        "identity_level": "connectivity",
    }
    prediction = {
        "kind": "molecule",
        "smiles": "F[C@@H](Cl)Br",
        "identity_level": "exact_stereo",
    }
    assert _structure_matches(gold, prediction) is True
    assert (
        _structure_matches({**gold, "identity_level": "exact_stereo"}, prediction)
        is False
    )
