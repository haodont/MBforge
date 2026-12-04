"""Contract tests for turning an annotation decision into schema-v2 gold."""

from __future__ import annotations

from tests.gold.annotate import _make_gold
from tests.gold.validate import validate_record

DOC = "abcdef12"
SHA = "a" * 64
DOC_META = {
    "doc_id": SHA,
    "file_name": "TEST.pdf",
    "jurisdiction": "CN",
    "kind": "A",
    "language": "zh",
    "translation": "none",
    "rendering": "scanned",
    "chemistry_pattern": ["example_per_compound"],
    "table_form": ["simple"],
    "family": "family-1",
}
DOCS = {DOC: DOC_META, SHA: DOC_META}


def _candidate() -> dict:
    return {
        "prediction_id": "silver:abcdef12:m1",
        "doc": {"doc_id": DOC, "sha256": SHA, "file_name": "TEST.pdf"},
        "anchor": {
            "kind": "table_cell",
            "key_space": "compound",
            "label_raw": "化合物7",
            "label_key": "7",
            "page": 2,
            "bbox": [10, 10, 100, 30],
            "evidence_id": "ev-anchor",
        },
        "subject": {
            "kind": "molecule",
            "smiles": "CCO",
            "identity_level": "connectivity",
            "page": 2,
            "bbox": [10, 40, 120, 140],
            "evidence_id": "ev-structure",
        },
        "measurement": {
            "measurement_id": "m1",
            "metric": "IC50",
            "measurement_kind": "quantitative",
            "value": {
                "raw_text": "<12 nM",
                "operator": "<",
                "canonical_value": 12,
                "canonical_unit": "nM",
            },
            "cell": {"page": 2, "table_idx": 0, "row_idx": 1, "col_idx": 2},
            "evidence_ids": ["ev-value"],
        },
    }


def test_accepted_decision_becomes_valid_v2_gold() -> None:
    gold = _make_gold(
        _candidate(),
        {
            "status": "accepted",
            "page_annotation": "exhaustive",
            "edits": {"measurement": {"value": {"raw_text": "12 nM"}}},
        },
        DOCS,
        annotator="A",
    )
    assert gold["schema_version"] == 2
    assert gold["doc"]["doc_id"] == DOC
    assert gold["doc"]["sha256"] == SHA
    assert gold["measurement"]["value"]["raw_text"] == "12 nM"
    assert gold["verification"]["sources"][0]["source"] == "human_confirm"
    assert validate_record(gold, DOCS) == []


def test_absent_decision_requires_an_exhaustive_page() -> None:
    candidate = _candidate()
    decision = {"status": "absent", "page_annotation": "targeted", "edits": {}}
    try:
        _make_gold(candidate, decision, DOCS, annotator="A")
    except ValueError as exc:
        assert "exhaustive" in str(exc)
    else:  # pragma: no cover - a failure names the missing contract
        raise AssertionError("targeted absent decision was accepted")

    decision["page_annotation"] = "exhaustive"
    gold = _make_gold(candidate, decision, DOCS, annotator="A")
    assert gold["gold_status"] == "absent"
    assert "subject" not in gold
    assert "measurement" not in gold
    assert validate_record(gold, DOCS) == []
