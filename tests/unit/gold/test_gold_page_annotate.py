"""A page workbench must persist a missing pair independently of silver."""

from __future__ import annotations

import json
from pathlib import Path

from tests.gold.page_annotate import PageApp

DOC = "abcdef12"
SHA = "a" * 64


def _manifest(path: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "documents": [
                    {
                        "doc_id": DOC,
                        "sha256": SHA,
                        "file_name": "TEST.pdf",
                        "jurisdiction": "CN",
                        "kind": "A",
                        "language": "zh",
                        "rendering": "scanned",
                        "chemistry_pattern": ["example_per_compound"],
                        "table_form": ["simple"],
                        "family": "family-1",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def test_missing_pair_is_stored_and_counted(tmp_path: Path) -> None:
    candidate = {
        "prediction_id": "silver:abcdef12:m1",
        "doc": {"doc_id": DOC, "sha256": SHA, "file_name": "TEST.pdf"},
        "anchor": {"page": 2, "label_raw": "7", "label_key": "7"},
        "measurement": {"metric": "IC50"},
    }
    app = PageApp(
        candidates=[candidate],
        manifest_path=_manifest(tmp_path / "manifest.json"),
        library_root=tmp_path / "library",
        work_dir=tmp_path / "work",
        annotator="A",
    )
    manual = app.add_manual(DOC, 2)
    assert manual["prediction_id"].startswith(f"manual:{DOC}:2:")
    assert manual["anchor"]["page"] == 2
    assert manual["anchor"]["evidence_id"] == ""

    reloaded = PageApp(
        candidates=[candidate],
        manifest_path=tmp_path / "manifest.json",
        library_root=tmp_path / "library",
        work_dir=tmp_path / "work",
        annotator="A",
    )
    assert manual["prediction_id"] in reloaded.state["manual"]
    page = next(item for item in reloaded.pages()["pages"] if item["page"] == 2)
    assert page["total"] == 2
    assert page["pending"] == 2
