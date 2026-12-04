"""Export silver activity candidates from the local Patent facts.

Silver records are a starting point for annotation, never gold. They may win an
argument about what the pipeline currently extracts, but they cannot prove that
the pipeline is right: a benchmark labelled by the system under test is
circular. The exporter therefore writes ``silver`` metadata and never
``gold_status`` or ``annotation``.

Each record contains what the annotator needs to inspect one candidate:

* the document (short library id + full SHA-256);
* the printed compound anchor and its evidence bbox;
* the structure from the ``molecules`` table, with its evidence when available;
* the activity measurement, including the raw cell, operator, units, cell
  coordinates and assay.

Usage::

    uv run python tests/gold/export_silver.py \
        --library-root library \
        --out .tmp/gold-silver.jsonl

    uv run python tests/gold/export_silver.py --doc-id 31fc2846 --limit 20
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]


def _configure_repositories() -> None:
    from mbforge.db.sqlite.repositories import create_repositories
    from mbforge.service.ports import configure_repository_factory

    configure_repository_factory(create_repositories)


def _sha256(path: Path) -> str:
    from hashlib import sha256

    digest = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _source_pdf(layout: Any, document: Any) -> Path | None:
    candidate = layout.storage_dir(document.doc_id) / document.file_name
    if candidate.is_file():
        return candidate
    legacy = layout.source_pdf(document.doc_id)
    if legacy.is_file():
        return legacy
    return None


def _bbox(values: Any) -> list[float] | None:
    if isinstance(values, dict):
        keys = ("x0", "y0", "x1", "y1")
        if all(key in values for key in keys):
            return [float(values[key]) for key in keys]
        return None
    if isinstance(values, (list, tuple)) and len(values) == 4:
        return [float(value) for value in values]
    return None


def _evidence_index(evidence: list[Any]) -> dict[str, Any]:
    return {row.evidence_id: row for row in evidence}


def _first_evidence(
    evidence_ids: list[str], evidence_by_id: dict[str, Any]
) -> Any | None:
    for evidence_id in evidence_ids:
        row = evidence_by_id.get(evidence_id)
        if row is not None:
            return row
    return None


def _assay_for(
    measurement: dict[str, Any], assays: dict[str, dict[str, Any]]
) -> dict[str, str] | None:
    assay_id = measurement.get("assay_method_id")
    raw = assays.get(str(assay_id)) if assay_id else None
    if not raw:
        return None
    assay: dict[str, str] = {}
    for field in ("target", "system", "endpoint", "assay_type"):
        value = raw.get(field)
        if isinstance(value, str) and value.strip():
            assay["method" if field == "assay_type" else field] = value.strip()
    return assay or None


def _identity_level(smiles: str) -> str:
    if "[2H]" in smiles or "[13C]" in smiles or "[15N]" in smiles:
        return "exact_isotopes"
    if "@" in smiles or "/" in smiles or "\\" in smiles:
        return "exact_stereo"
    return "connectivity"


def _inchikey(smiles: str) -> str | None:
    try:
        from rdkit import Chem
    except ImportError:
        return None
    molecule = Chem.MolFromSmiles(smiles)
    if molecule is None:
        return None
    try:
        return Chem.MolToInchiKey(molecule)
    except Exception:  # noqa: BLE001 - an unavailable InChI key is optional
        return None


def _subject(
    molecule: dict[str, Any] | None, evidence: list[dict[str, Any]]
) -> dict[str, Any] | None:
    if not molecule:
        return None
    smiles = str(
        molecule.get("canonical_smiles") or molecule.get("smiles") or ""
    ).strip()
    if not smiles:
        return None
    subject: dict[str, Any] = {
        "kind": "molecule",
        "smiles": smiles,
        "identity_level": _identity_level(smiles),
    }
    esmiles = str(molecule.get("esmiles") or "").strip()
    if esmiles and esmiles != smiles:
        subject["esmiles"] = esmiles
    inchikey = _inchikey(smiles)
    if inchikey:
        subject["inchikey"] = inchikey
    if evidence:
        first = evidence[0]
        bbox = _bbox(first.get("bbox"))
        page = first.get("page")
        evidence_id = first.get("evidence_id")
        if isinstance(page, int):
            subject["page"] = page
        if bbox:
            subject["bbox"] = bbox
        if evidence_id:
            subject["evidence_id"] = evidence_id
    return subject


def _anchor(
    measurement: dict[str, Any],
    entry: dict[str, Any] | None,
    evidence_by_id: dict[str, Any],
) -> dict[str, Any] | None:
    provenance = measurement.get("provenance") or {}
    label_raw = str(
        provenance.get("reference_raw") or (entry or {}).get("label_raw") or ""
    ).strip()
    label_key = str(
        provenance.get("reference_key") or (entry or {}).get("label_key") or ""
    ).strip()
    if not label_raw or not label_key:
        return None
    evidence_ids = list(measurement.get("evidence_ids") or [])
    first = _first_evidence(evidence_ids, evidence_by_id)
    page = measurement.get("page_num") or (first.page if first is not None else None)
    bbox = _bbox(first.bbox) if first is not None else None
    if not isinstance(page, int) or not bbox or not evidence_ids:
        return None
    key_space = "example" if label_key.startswith("@example:") else "compound"
    return {
        "kind": "table_cell" if measurement.get("table_idx") is not None else "prose",
        "key_space": key_space,
        "label_raw": label_raw,
        "label_key": label_key,
        "page": page,
        "bbox": bbox,
        "evidence_id": evidence_ids[0],
    }


def _measurement(
    measurement: dict[str, Any], assays: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "measurement_id": measurement.get("measurement_id", ""),
        "metric": measurement.get("metric") or "",
        "measurement_kind": measurement.get("measurement_kind") or "quantitative",
        "value": measurement.get("value") or {},
        "cell": {
            "page": measurement.get("page_num"),
            "table_idx": measurement.get("table_idx"),
            "row_idx": measurement.get("row_idx"),
            "col_idx": measurement.get("col_idx"),
        },
        "evidence_ids": list(measurement.get("evidence_ids") or []),
    }
    if measurement.get("linking_status"):
        payload["linking_status"] = measurement["linking_status"]
    assay = _assay_for(measurement, assays)
    if assay:
        payload["assay"] = assay
    return payload


def export_records(
    library_root: Path,
    *,
    doc_ids: list[str] | None = None,
    limit: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Return silver candidate records and counters for skipped inputs."""
    from mbforge.foundation.layout import LibraryLayout
    from mbforge.foundation.logger import get_logger
    from mbforge.service.pipeline.artifacts.evidence_join import (
        load_document_evidence,
    )
    from mbforge.service.use_cases.documents.library import LibraryStore
    from mbforge.service.use_cases.documents.patent_facts import load_patent_facts
    from mbforge.service.use_cases.molecule.queries import molecule_evidence_chain

    logger = get_logger(__name__)
    layout = LibraryLayout(library_root)
    store = LibraryStore.get(library_root)
    documents = store.list_documents()
    if doc_ids:
        wanted = set(doc_ids)
        documents = [document for document in documents if document.doc_id in wanted]

    records: list[dict[str, Any]] = []
    counters = {
        "documents": 0,
        "measurements": 0,
        "without_anchor": 0,
        "without_structure": 0,
        "duplicate": 0,
    }
    seen: set[str] = set()
    molecule_cache: dict[str, tuple[dict[str, Any] | None, list[dict[str, Any]]]] = {}

    for document in documents:
        facts = load_patent_facts(library_root, document.doc_id)
        if facts is None:
            logger.warning("No patent facts for %s; skipped", document.doc_id)
            continue
        pdf = _source_pdf(layout, document)
        if pdf is None:
            logger.warning("No stored PDF for %s; skipped", document.doc_id)
            continue
        counters["documents"] += 1
        sha256 = _sha256(pdf)
        evidence_by_id = _evidence_index(
            load_document_evidence(library_root, document.doc_id)
        )
        assays = {
            str(item.get("assay_method_id")): item
            for item in facts.assay_methods
            if item.get("assay_method_id")
        }
        entries = {
            str(item.get("entry_id")): item
            for item in facts.entries
            if item.get("entry_id")
        }

        for measurement in facts.measurements:
            if limit is not None and len(records) >= limit:
                return records, counters
            counters["measurements"] += 1
            measurement_id = str(measurement.get("measurement_id") or "")
            if not measurement_id or measurement_id in seen:
                counters["duplicate"] += 1
                continue
            seen.add(measurement_id)
            entry = entries.get(str(measurement.get("compound_entry_id") or ""))
            anchor = _anchor(measurement, entry, evidence_by_id)
            if anchor is None:
                counters["without_anchor"] += 1
                continue

            mol_id = str(measurement.get("mol_id") or "")
            if mol_id and mol_id not in molecule_cache:
                try:
                    molecule, evidence = molecule_evidence_chain(library_root, mol_id)
                except Exception:  # noqa: BLE001 - a missing row is not a crash
                    molecule, evidence = None, []
                molecule_cache[mol_id] = (molecule, evidence)
            molecule, evidence = molecule_cache.get(mol_id, (None, []))
            subject = _subject(molecule, evidence)
            if subject is None:
                counters["without_structure"] += 1

            records.append(
                {
                    "prediction_id": f"silver:{document.doc_id}:{measurement_id}",
                    "doc": {
                        "doc_id": document.doc_id,
                        "sha256": sha256,
                        "file_name": document.file_name,
                    },
                    "anchor": anchor,
                    "subject": subject,
                    "relation_type": "measured_as",
                    "measurement": _measurement(measurement, assays),
                    "silver": {
                        "source": "patent_facts",
                        "measurement_id": measurement_id,
                        "linking_status": measurement.get("linking_status", ""),
                        "structure_source": "molecules" if subject else "",
                    },
                }
            )
    return records, counters


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library-root", type=Path, default=REPO_ROOT / "library")
    parser.add_argument(
        "--out",
        type=Path,
        default=REPO_ROOT / ".tmp" / "gold-silver.jsonl",
    )
    parser.add_argument("--doc-id", action="append", dest="doc_ids")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args(argv)

    _configure_repositories()
    records, counters = export_records(
        args.library_root, doc_ids=args.doc_ids, limit=args.limit
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(
        "silver: {records} records from {documents} documents "
        "({measurements} measurements; {without_anchor} without anchor; "
        "{without_structure} without structure; {duplicate} duplicate)".format(
            records=len(records),
            **counters,
        )
    )
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
