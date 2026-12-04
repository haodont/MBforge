"""Evaluate activity predictions against the gold relation-pair set.

The evaluator is deliberately independent of the production pipeline: it reads
one JSONL of gold records (schema v1 or v2) and one JSONL of predictions. A
prediction may carry the activity measurement written by a model or by the
silver exporter; it does not have to look like a complete gold record.

Matching is conjunctive, as the gold protocol requires:

* document identity (full SHA-256 when present, otherwise ``doc_id``);
* the printed anchor (same evidence id, or bbox IoU >= 0.5 on the same page);
* the structure at the gold record's ``identity_level``;
* the relation type;
* the activity measurement, when the gold record carries one.

Unmatched predictions are false positives only on exhaustively annotated pages.
On targeted pages they are ``unjudged``: an unmatched commit is not evidence of
a wrong answer when the annotator only checked selected pairs.

Usage::

    uv run python tests/gold/evaluate.py \
        --gold tests/gold/annotations/activity.v2.jsonl \
        --predictions .tmp/silver.jsonl

    uv run python tests/gold/evaluate.py --help
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DEFAULT_MANIFEST = HERE / "manifest.json"
DEFAULT_IDENTITY_LEVEL = "connectivity"
_EPSILON = 1e-6


def _norm_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _as_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), 1
    ):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"{path}:{line_number}: invalid JSON: {exc}") from exc
        if not isinstance(record, dict):
            raise SystemExit(f"{path}:{line_number}: record must be an object")
        records.append(record)
    return records


def load_aliases(path: Path) -> dict[str, str]:
    """Map a document id, short id or digest to its canonical digest."""
    if not path.is_file():
        return {}
    manifest = json.loads(path.read_text(encoding="utf-8"))
    aliases: dict[str, str] = {}
    for document in manifest.get("documents") or []:
        if not isinstance(document, dict):
            continue
        doc_id = str(document.get("doc_id") or "")
        digest = str(document.get("sha256") or (doc_id if len(doc_id) == 64 else ""))
        if not digest:
            continue
        for alias in {doc_id, digest, digest[:8]}:
            if alias:
                aliases[alias] = digest
    return aliases


def _doc_key(record: dict[str, Any], aliases: dict[str, str]) -> str:
    doc = record.get("doc") or {}
    digest = str(doc.get("sha256") or "")
    if digest:
        return digest
    doc_id = str(doc.get("doc_id") or "")
    return aliases.get(doc_id, doc_id)


def _iou(left: Any, right: Any) -> float:
    if not (
        isinstance(left, list)
        and isinstance(right, list)
        and len(left) == 4
        and len(right) == 4
    ):
        return 0.0
    lx0, ly0, lx1, ly1 = (float(value) for value in left)
    rx0, ry0, rx1, ry1 = (float(value) for value in right)
    intersection_w = max(0.0, min(lx1, rx1) - max(lx0, rx0))
    intersection_h = max(0.0, min(ly1, ry1) - max(ly0, ry0))
    intersection = intersection_w * intersection_h
    union = (lx1 - lx0) * (ly1 - ly0) + (rx1 - rx0) * (ry1 - ry0) - intersection
    return intersection / union if union > 0 else 0.0


def _anchor_matches(gold: dict[str, Any], prediction: dict[str, Any]) -> bool:
    left = gold.get("anchor") or {}
    right = prediction.get("anchor") or {}
    if _norm_text(left.get("label_key")) != _norm_text(right.get("label_key")):
        return False
    left_id = left.get("evidence_id")
    if left_id and left_id == right.get("evidence_id"):
        return True
    if left.get("page") != right.get("page"):
        return False
    return _iou(left.get("bbox"), right.get("bbox")) >= 0.5


def _rdkit_canonical(smiles: str, level: str) -> str | None:
    try:
        from rdkit import Chem
    except ImportError:
        return None
    molecule = Chem.MolFromSmiles(smiles)
    if molecule is None:
        return None
    try:
        if level == "parent_after_desalting":
            from rdkit.Chem.MolStandardize import rdMolStandardize

            molecule = rdMolStandardize.FragmentParent(molecule)
        elif level == "tautomer_collapsed":
            from rdkit.Chem.MolStandardize import rdMolStandardize

            molecule = rdMolStandardize.TautomerEnumerator().Canonicalize(molecule)
    except Exception:  # noqa: BLE001 - standardization is an optional enrichment
        pass
    isomeric = level in {"exact_stereo", "exact_isotopes"}
    return Chem.MolToSmiles(molecule, isomericSmiles=isomeric)


def _structure_matches(
    gold_subject: dict[str, Any], prediction_subject: dict[str, Any]
) -> bool:
    level = str(gold_subject.get("identity_level") or DEFAULT_IDENTITY_LEVEL)
    gold_kind = gold_subject.get("kind")
    pred_kind = prediction_subject.get("kind")
    if gold_kind != pred_kind:
        return False
    if gold_kind == "scaffold":
        return _norm_text(
            gold_subject.get("esmiles") or gold_subject.get("scaffold_id")
        ) == _norm_text(
            prediction_subject.get("esmiles") or prediction_subject.get("scaffold_id")
        )

    gold_smiles = str(gold_subject.get("smiles") or "")
    pred_smiles = str(prediction_subject.get("smiles") or "")
    if gold_smiles and pred_smiles:
        gold_canonical = _rdkit_canonical(gold_smiles, level)
        pred_canonical = _rdkit_canonical(pred_smiles, level)
        if gold_canonical is not None and pred_canonical is not None:
            return gold_canonical == pred_canonical
        return _norm_text(gold_smiles) == _norm_text(pred_smiles)

    gold_key = str(gold_subject.get("inchikey") or "")
    pred_key = str(prediction_subject.get("inchikey") or "")
    if gold_key and pred_key:
        if level == "connectivity":
            return gold_key[:14] == pred_key[:14]
        return gold_key == pred_key
    return _norm_text(gold_smiles or gold_key) == _norm_text(pred_smiles or pred_key)


def _value_matches(gold: dict[str, Any], prediction: dict[str, Any]) -> bool:
    gold_raw = _norm_text(gold.get("raw_text"))
    pred_raw = _norm_text(prediction.get("raw_text"))
    if gold_raw and pred_raw and gold_raw != pred_raw:
        return False
    if gold_raw and not pred_raw:
        return False
    gold_operator = _norm_text(gold.get("operator"))
    pred_operator = _norm_text(prediction.get("operator"))
    if gold_operator and pred_operator and gold_operator != pred_operator:
        return False
    gold_qualitative = _norm_text(gold.get("qualitative_value"))
    pred_qualitative = _norm_text(prediction.get("qualitative_value"))
    if gold_qualitative and pred_qualitative and gold_qualitative != pred_qualitative:
        return False
    gold_value = _as_number(gold.get("canonical_value"))
    pred_value = _as_number(prediction.get("canonical_value"))
    if gold_value is not None:
        if pred_value is None:
            return False
        if abs(gold_value - pred_value) > max(_EPSILON, abs(gold_value) * 1e-9):
            return False
        gold_unit = _norm_text(gold.get("canonical_unit")).casefold()
        pred_unit = _norm_text(prediction.get("canonical_unit")).casefold()
        if gold_unit and pred_unit and gold_unit != pred_unit:
            return False
    return True


def _cell_matches(gold: dict[str, Any], prediction: dict[str, Any]) -> bool:
    if gold.get("page") != prediction.get("page"):
        return False
    for field in ("table_idx", "row_idx", "col_idx"):
        gold_value = gold.get(field)
        pred_value = prediction.get(field)
        if (
            gold_value is not None
            and pred_value is not None
            and gold_value != pred_value
        ):
            return False
    return True


def _measurement_matches(
    gold_measurement: dict[str, Any], pred_measurement: dict[str, Any]
) -> bool:
    if (
        _norm_text(gold_measurement.get("metric")).casefold()
        != _norm_text(pred_measurement.get("metric")).casefold()
    ):
        return False
    gold_kind = gold_measurement.get("measurement_kind")
    pred_kind = pred_measurement.get("measurement_kind")
    if gold_kind and pred_kind and gold_kind != pred_kind:
        return False
    if not _value_matches(
        gold_measurement.get("value") or {},
        pred_measurement.get("value") or {},
    ):
        return False
    if not _cell_matches(
        gold_measurement.get("cell") or {},
        pred_measurement.get("cell") or {},
    ):
        return False
    gold_assay = gold_measurement.get("assay") or {}
    pred_assay = pred_measurement.get("assay") or {}
    for field in ("target", "system", "method", "endpoint"):
        gold_value = _norm_text(gold_assay.get(field)).casefold()
        pred_value = _norm_text(pred_assay.get(field)).casefold()
        if gold_value and pred_value and gold_value != pred_value:
            return False
    return True


def _record_matches(
    gold: dict[str, Any],
    prediction: dict[str, Any],
    aliases: dict[str, str],
) -> bool:
    if _doc_key(gold, aliases) != _doc_key(prediction, aliases):
        return False
    if gold.get("relation_type") != prediction.get("relation_type"):
        return False
    if not _anchor_matches(gold, prediction):
        return False
    if (
        "object" in gold
        and "object" in prediction
        and not _structure_matches(gold["object"], prediction["object"])
    ):
        return False
    if gold.get("relation_type") == "measured_as" or "subject" in gold:
        if "subject" not in prediction:
            return False
        if not _structure_matches(gold["subject"], prediction["subject"]):
            return False
    if "measurement" in gold:
        if "measurement" not in prediction:
            return False
        if not _measurement_matches(gold["measurement"], prediction["measurement"]):
            return False
    return True


def _page_annotations(
    gold_records: list[dict[str, Any]], aliases: dict[str, str]
) -> dict[tuple[str, int], str]:
    pages: dict[tuple[str, int], str] = {}
    for record in gold_records:
        anchor = record.get("anchor") or {}
        page = anchor.get("page")
        if not isinstance(page, int):
            continue
        key = (_doc_key(record, aliases), page)
        current = pages.get(key)
        annotation = record.get("page_annotation")
        if current == "exhaustive" or annotation == "exhaustive":
            pages[key] = "exhaustive"
        else:
            pages[key] = annotation or "targeted"
    return pages


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _component_hits(
    gold: dict[str, Any],
    predictions: list[dict[str, Any]],
    aliases: dict[str, str],
) -> tuple[bool, bool, bool]:
    """Whether any prediction owns the anchor, structure and measurement."""
    gold_key = _doc_key(gold, aliases)
    anchor = any(
        _doc_key(prediction, aliases) == gold_key
        and gold.get("relation_type") == prediction.get("relation_type")
        and _anchor_matches(gold, prediction)
        for prediction in predictions
    )
    structure = bool(
        anchor
        and "subject" in gold
        and any(
            _doc_key(prediction, aliases) == gold_key
            and gold.get("relation_type") == prediction.get("relation_type")
            and _anchor_matches(gold, prediction)
            and "subject" in prediction
            and _structure_matches(gold["subject"], prediction["subject"])
            for prediction in predictions
        )
    )
    measurement = bool(
        structure
        and "measurement" in gold
        and any(
            _doc_key(prediction, aliases) == gold_key
            and gold.get("relation_type") == prediction.get("relation_type")
            and _anchor_matches(gold, prediction)
            and "subject" in prediction
            and _structure_matches(gold["subject"], prediction["subject"])
            and "measurement" in prediction
            and _measurement_matches(gold["measurement"], prediction["measurement"])
            for prediction in predictions
        )
    )
    return anchor, structure, measurement


def evaluate_records(
    gold_records: list[dict[str, Any]],
    predictions: list[dict[str, Any]],
    aliases: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Return pair, component and coverage metrics for one prediction set."""
    aliases = aliases or {}
    gold_present = [
        record for record in gold_records if record.get("gold_status") == "present"
    ]
    pages = _page_annotations(gold_records, aliases)
    gold_docs = {_doc_key(record, aliases) for record in gold_records}
    used: set[int] = set()
    tp = fn = 0
    anchor_hits = structure_hits = measurement_hits = 0
    false_links = 0

    for gold in gold_present:
        anchor_hit, structure_hit, measurement_hit = _component_hits(
            gold, predictions, aliases
        )
        anchor_hits += int(anchor_hit)
        structure_hits += int(structure_hit)
        measurement_hits += int(measurement_hit)

        match_index = next(
            (
                index
                for index, prediction in enumerate(predictions)
                if index not in used and _record_matches(gold, prediction, aliases)
            ),
            None,
        )
        if match_index is None:
            fn += 1
        else:
            used.add(match_index)
            tp += 1

    fp = unjudged = out_of_scope = 0
    for index, prediction in enumerate(predictions):
        if index in used:
            continue
        prediction_key = _doc_key(prediction, aliases)
        anchor = prediction.get("anchor") or {}
        page = anchor.get("page")
        annotation = (
            pages.get((prediction_key, page)) if isinstance(page, int) else None
        )
        if annotation == "exhaustive":
            fp += 1
        elif annotation == "targeted" or prediction_key in gold_docs:
            unjudged += 1
        else:
            out_of_scope += 1
        if annotation != "exhaustive":
            continue
        anchor_match = any(
            _doc_key(gold, aliases) == prediction_key
            and gold.get("gold_status") == "present"
            and gold.get("relation_type") == prediction.get("relation_type")
            and _anchor_matches(gold, prediction)
            for gold in gold_present
        )
        if anchor_match:
            false_links += 1

    precision = _ratio(tp, tp + fp)
    recall = _ratio(tp, tp + fn)
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision is not None and recall is not None and precision + recall
        else None
    )
    present_count = len(gold_present)
    return {
        "gold_present": present_count,
        "predictions": len(predictions),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "unjudged": unjudged,
        "out_of_scope": out_of_scope,
        "false_links": false_links,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "commit_coverage": _ratio(len(predictions), present_count),
        "anchor_recall": _ratio(anchor_hits, present_count),
        "structure_recall": _ratio(structure_hits, present_count),
        "measurement_recall": _ratio(measurement_hits, present_count),
    }


def _print_summary(metrics: dict[str, Any]) -> None:
    def percent(value: Any) -> str:
        return "n/a" if value is None else f"{value:.3f}"

    print(
        f"gold present: {metrics['gold_present']}  predictions: {metrics['predictions']}"
    )
    print(
        "TP {tp}  FP {fp}  FN {fn}  unjudged {unjudged}  out-of-scope {out}".format(
            tp=metrics["tp"],
            fp=metrics["fp"],
            fn=metrics["fn"],
            unjudged=metrics["unjudged"],
            out=metrics["out_of_scope"],
        )
    )
    print(
        f"precision {percent(metrics['precision'])}  "
        f"recall {percent(metrics['recall'])}  f1 {percent(metrics['f1'])}"
    )
    print(
        "coverage {coverage}  anchor-recall {anchor}  "
        "structure-recall {structure}  measurement-recall {measurement}".format(
            coverage=percent(metrics["commit_coverage"]),
            anchor=percent(metrics["anchor_recall"]),
            structure=percent(metrics["structure_recall"]),
            measurement=percent(metrics["measurement_recall"]),
        )
    )
    print(f"false links on exhaustive pages: {metrics['false_links']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gold", type=Path, required=True)
    parser.add_argument("--predictions", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--json", type=Path, dest="json_out")
    args = parser.parse_args(argv)

    aliases = load_aliases(args.manifest)
    gold = _load_jsonl(args.gold)
    predictions = _load_jsonl(args.predictions)
    metrics = evaluate_records(gold, predictions, aliases)
    _print_summary(metrics)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(metrics, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
