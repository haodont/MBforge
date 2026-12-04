"""The structure-activity CSV contract: one row per attributed reading."""

from __future__ import annotations

import csv
import io
from typing import Any

import pytest

from mbforge.service.use_cases.documents import sar_export


def _molecule(*, activities: list[dict[str, Any]], **overrides: Any) -> dict[str, Any]:
    row = {
        "mol_id": "mol-1",
        "canonical_smiles": "CCO",
        "esmiles": "",
        "name": "化合物 1",
        "source_doc": "doc-1",
        "review_status": "pending",
        "structure_role": "example",
        "structure_evidence_id": "e-structure",
        "structure_page": 7,
        "structure_bbox": [1.0, 2.0, 3.0, 4.0],
        "mass_check": "match",
        "activities": activities,
    }
    row.update(overrides)
    return row


def _activity(**overrides: Any) -> dict[str, Any]:
    row = {
        "measurement_id": "m-1",
        "metric": "IC50",
        "target": "MRGPRX2",
        "species": "human",
        "assay_type": "cell",
        "assay_description": "Ca2+ flux",
        "value_canonical": 12.0,
        "unit_canonical": "nM",
        "value_original": 0.012,
        "unit_original": "uM",
        "operator": "=",
        "value_text": "12",
        "page_num": 8,
        "table_idx": 1,
        "row_idx": 2,
        "evidence_ids": ["e-reading-1", "e-reading-2"],
        "review_status": "accepted",
        "attribution_method": "human",
        "attribution_confidence": 0.9,
        "attribution_review_status": "accepted",
        "activity_type": "IC50",
        "value": 12.0,
        "unit": "nM",
    }
    row.update(overrides)
    return row


def test_csv_keeps_one_row_per_reading_and_repeats_the_structure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A molecule with two readings is two CSV rows, not a collapsed list.

    The structure columns repeat and the value evidence stays on the row it
    belongs to, so a spreadsheet can sort and filter without parsing a nested
    representation.
    """
    pages = [
        {
            "items": [
                _molecule(
                    activities=[
                        _activity(),
                        _activity(
                            measurement_id="m-2",
                            metric="EC50",
                            value_canonical=34.0,
                            unit_canonical="nM",
                            evidence_ids=["e-reading-3"],
                        ),
                    ]
                )
            ],
            "truncated": True,
            "next_offset": 1,
            "unmeasured": 2,
        },
        {
            "items": [
                _molecule(
                    activities=[],
                    mol_id="mol-2",
                    canonical_smiles="c1ccccc1",
                    name="",
                    structure_evidence_id="",
                    structure_bbox=None,
                )
            ],
            "truncated": False,
            "next_offset": None,
            "unmeasured": 2,
        },
    ]
    calls: list[dict[str, Any]] = []

    def fake_series(_root: str, **kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return pages[len(calls) - 1]

    monkeypatch.setattr(sar_export, "analyze_series", fake_series)

    result = sar_export.build_sar_csv(
        "library", "doc-1", metric="IC50", include_unmeasured=True
    )

    assert result.row_count == 3
    assert result.molecule_count == 2
    assert result.unmeasured == 2
    assert result.content.startswith(b"\xef\xbb\xbf")
    reader = csv.DictReader(io.StringIO(result.content.decode("utf-8-sig"), newline=""))
    rows = list(reader)
    assert len(rows) == 3
    assert rows[0]["doc_id"] == "doc-1"
    assert rows[0]["structure_doc_id"] == "doc-1"
    assert rows[0]["compound"] == "化合物 1"
    assert rows[0]["smiles"] == "CCO"
    assert rows[0]["metric"] == "IC50"
    assert rows[0]["value"] == "12.0"
    assert rows[0]["operator"] == "="
    assert rows[0]["activity_evidence_ids"] == "e-reading-1;e-reading-2"
    assert rows[0]["structure_evidence_id"] == "e-structure"
    assert rows[0]["structure_bbox"] == "[1.0,2.0,3.0,4.0]"
    assert rows[1]["metric"] == "EC50"
    assert rows[2]["smiles"] == "c1ccccc1"
    assert rows[2]["metric"] == ""
    assert calls[0]["measured_only"] is False
    assert calls[1]["offset"] == 1
