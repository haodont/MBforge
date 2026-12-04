"""Adjudication must merge identical passes and surface any difference."""

from __future__ import annotations

import json
from pathlib import Path

from tests.gold.adjudicate import adjudicate
from tests.unit.gold.test_gold_annotate import DOCS, _candidate


def _state(edits: dict) -> dict:
    return {
        "annotator": "A",
        "decisions": {
            "silver:abcdef12:m1": {
                "status": "accepted",
                "page_annotation": "exhaustive",
                "edits": edits,
                "notes": "",
            }
        },
    }


def test_adjudication_reports_a_measurement_difference(tmp_path: Path) -> None:
    candidate = _candidate()
    out = tmp_path / "gold.jsonl"
    report = tmp_path / "disagreements.jsonl"

    code = adjudicate(
        candidates=[candidate],
        docs=DOCS,
        state_a=_state({}),
        state_b=_state({"measurement": {"value": {"raw_text": "12 nM"}}}),
        out=out,
        report=report,
        resolve=False,
    )
    assert code == 1
    assert out.read_text(encoding="utf-8") == ""
    disagreement = json.loads(report.read_text(encoding="utf-8"))
    assert disagreement["prediction_id"] == "silver:abcdef12:m1"
    assert disagreement["gold_a"]["measurement"]["value"]["raw_text"] == "<12 nM"
    assert disagreement["gold_b"]["measurement"]["value"]["raw_text"] == "12 nM"


def test_adjudication_merges_identical_decisions(tmp_path: Path) -> None:
    out = tmp_path / "gold.jsonl"
    report = tmp_path / "disagreements.jsonl"
    code = adjudicate(
        candidates=[_candidate()],
        docs=DOCS,
        state_a=_state({}),
        state_b=_state({}),
        out=out,
        report=report,
        resolve=False,
    )
    assert code == 0
    assert len(out.read_text(encoding="utf-8").splitlines()) == 1
    assert report.read_text(encoding="utf-8") == ""
