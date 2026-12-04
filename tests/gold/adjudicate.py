"""Adjudicate two independent v2 annotation passes.

Both annotators use ``annotate.py`` against the same silver candidate file, with
separate ``--annotator`` values. This script compares their decisions:

* identical decisions become agreed gold records;
* any difference is reported with both decisions;
* ``--resolve`` walks the disagreements and asks the adjudicator to keep A or B.

The adjudicator should decide from the page image, not from the silver fields.
Run ``annotate.py --annotator C`` afterwards if a disagreement needs a corrected
record rather than either submitted one.

Usage::

    uv run python tests/gold/adjudicate.py \
        --work-dir .tmp/gold-annotation --a A --b B \
        --candidates .tmp/gold-silver.jsonl \
        --out tests/gold/annotations/activity.v2.jsonl \
        --report .tmp/gold-disagreements.jsonl --resolve
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DEFAULT_MANIFEST = HERE / "manifest.json"
DEFAULT_CANDIDATES = Path(".tmp/gold-silver.jsonl")
DEFAULT_WORK_DIR = Path(".tmp/gold-annotation")

try:
    from .annotate import (
        _load_jsonl,
        _load_state,
        _make_gold,
        _manifest_doc,
        _state_path,
    )
    from .validate import load_manifest
except ImportError:  # pragma: no cover - direct script execution
    from annotate import (
        _load_jsonl,
        _load_state,
        _make_gold,
        _manifest_doc,
        _state_path,
    )
    from validate import load_manifest

EXPORTED_STATUSES = {"accepted", "absent", "insufficient"}


def _gold(
    candidate: dict[str, Any],
    decision: dict[str, Any],
    docs: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    status = decision.get("status")
    if status not in EXPORTED_STATUSES:
        return None
    return _make_gold(candidate, decision, docs, annotator="adjudicated")


def _same(left: dict[str, Any] | None, right: dict[str, Any] | None) -> bool:
    if left is None or right is None:
        return left is right
    left = {key: value for key, value in left.items() if key != "annotation"}
    right = {key: value for key, value in right.items() if key != "annotation"}
    return json.dumps(left, sort_keys=True, ensure_ascii=False) == json.dumps(
        right, sort_keys=True, ensure_ascii=False
    )


def _describe(decision: dict[str, Any]) -> str:
    status = decision.get("status", "pending")
    if status in EXPORTED_STATUSES:
        gold = decision.get("gold") or {}
        return (
            f"{status} {gold.get('gold_status')} "
            f"{gold.get('measurement', {}).get('metric', '')} "
            f"{gold.get('measurement', {}).get('value', {}).get('raw_text', '')}"
        )
    return status


def _write(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def adjudicate(
    *,
    candidates: list[dict[str, Any]],
    docs: dict[str, dict[str, Any]],
    state_a: dict[str, Any],
    state_b: dict[str, Any],
    out: Path,
    report: Path,
    resolve: bool,
) -> int:
    agreed: list[dict[str, Any]] = []
    disagreements: list[dict[str, Any]] = []
    for candidate in candidates:
        prediction_id = str(candidate.get("prediction_id"))
        decision_a = state_a["decisions"].get(prediction_id) or {}
        decision_b = state_b["decisions"].get(prediction_id) or {}
        gold_a = _gold(candidate, decision_a, docs)
        gold_b = _gold(candidate, decision_b, docs)
        if _same(gold_a, gold_b):
            if gold_a is not None:
                agreed.append(gold_a)
            continue
        disagreements.append(
            {
                "prediction_id": prediction_id,
                "label": (candidate.get("anchor") or {}).get("label_raw", ""),
                "page": (candidate.get("anchor") or {}).get("page"),
                "a": decision_a,
                "b": decision_b,
                "gold_a": gold_a,
                "gold_b": gold_b,
            }
        )

    final = list(agreed)
    if resolve:
        print(f"agreed: {len(agreed)}  disagreements: {len(disagreements)}")
        for item in disagreements:
            print()
            print(
                f"{item['prediction_id']}  {item['label']}  p{item['page']}\n"
                f"  A: {_describe(item['a'])}\n"
                f"  B: {_describe(item['b'])}"
            )
            choice = input("keep [a/b/skip] (default skip): ").strip().lower() or "skip"
            if choice == "a" and item["gold_a"] is not None:
                final.append(item["gold_a"])
            elif choice == "b" and item["gold_b"] is not None:
                final.append(item["gold_b"])
    else:
        print(
            f"agreed: {len(agreed)}  disagreements: {len(disagreements)}; "
            f"wrote only agreed records (rerun with --resolve)"
        )

    _write(out, final)
    _write(report, disagreements)
    print(f"merged gold: {len(final)} -> {out}")
    print(f"disagreements: {len(disagreements)} -> {report}")
    return 1 if disagreements and not resolve else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidates", type=Path, default=DEFAULT_CANDIDATES)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_DIR)
    parser.add_argument("--a", default="A")
    parser.add_argument("--b", default="B")
    parser.add_argument(
        "--out",
        type=Path,
        default=HERE / "annotations" / "activity.v2.jsonl",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=Path(".tmp/gold-disagreements.jsonl"),
    )
    parser.add_argument("--resolve", action="store_true")
    parser.add_argument("--doc-id", action="append", dest="doc_ids")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args(argv)

    docs = load_manifest(args.manifest)
    state_a = _load_state(_state_path(args.work_dir, args.a), args.a)
    state_b = _load_state(_state_path(args.work_dir, args.b), args.b)
    candidates = [
        candidate
        for candidate in _load_jsonl(args.candidates)
        if _manifest_doc(candidate, docs) is not None
    ]
    seen = {str(candidate.get("prediction_id")) for candidate in candidates}
    for manual in [
        *(state_a.get("manual") or {}).values(),
        *(state_b.get("manual") or {}).values(),
    ]:
        prediction_id = str(manual.get("prediction_id"))
        if prediction_id not in seen and _manifest_doc(manual, docs) is not None:
            seen.add(prediction_id)
            candidates.append(manual)
    if args.doc_ids:
        wanted = set(args.doc_ids)
        candidates = [
            candidate
            for candidate in candidates
            if (candidate.get("doc") or {}).get("doc_id") in wanted
        ]
    if args.limit is not None:
        candidates = candidates[: args.limit]
    return adjudicate(
        candidates=candidates,
        docs=docs,
        state_a=state_a,
        state_b=state_b,
        out=args.out,
        report=args.report,
        resolve=args.resolve,
    )


if __name__ == "__main__":
    sys.exit(main())
