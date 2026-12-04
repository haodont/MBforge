#!/usr/bin/env python
"""Cluster patent PDFs into families by the priority numbers printed on page 1.

Read-only, and independent of any metadata provider: one page render plus one OCR
call per PDF, then a union-find over the normalised application/priority numbers.
Measured on the 54-document MRGPRX2 sample: 13 families over 30 documents, i.e.
30% of the pages never need a second parse.

Two traps this file exists to encode (both cost a measurement round):

- ``\\b`` does not exist between a CJK character and a digit (both are ``\\w``), so
  ``美國63/680,833`` never matches a ``\\b``-anchored pattern — use ``(?<!\\d)``;
- CN/TW front pages print priorities as ``(66)本国優先権データ 202311089453.1``,
  not in the US/WO ``62/123,456`` shape, so a US/WO-only pattern set finds nothing
  on a Chinese filing.

Usage::

    python docs/skills/patent-retrieval/family_keys.py <dir-or-pdf> [...] --json out.json

The page-1 OCR uses the production reader (``mbforge.foundation.inference.ocr
.page_text``) when the repository is importable, and falls back to the PDF text
layer, which exists on about one document in nine.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "src"))

ZOOM = 2.0
MIN_DIGITS = 7

PATTERNS = (
    re.compile(r"PCT/[A-Z]{2}\d{4}/\d{6}", re.IGNORECASE),
    re.compile(r"(?<!\d)(?:6[0-9]|1[0-9]|2[0-9])/\s?\d{3},?\d{3}(?!\d)"),
    re.compile(r"(?:19|20)\d{2}[12389]\s?\d{7}(?:\s?\.\s?[0-9Xx])?"),
    re.compile(r"(?:特願|特表|特開)\s?((?:19|20)\d{2})\s?-\s?\d{4,6}"),
    re.compile(r"10-\s?(?:19|20)\d{2}\s?-\s?\d{6,7}"),
    re.compile(r"(?<!\d)EP\s?\d{2}\d{6}\.\d(?!\d)"),
    re.compile(r"第?\s?(?:10[0-9]|11[0-4])\d{6}\s?號"),
)


def page1_text(pdf: Path) -> tuple[str, str]:
    """Page-1 text of *pdf* and how it was obtained (``ocr`` or ``text-layer``)."""
    import pymupdf

    try:
        from mbforge.service.pipeline.layout import parse as layout_parse

        with pymupdf.open(pdf) as document:
            image = layout_parse.render_page_rgb(document.load_page(0), ZOOM)
        from mbforge.foundation.inference.ocr import page_text

        height, width = image.shape[:2]
        texts = page_text.read_text_in_boxes(
            image, [(pdf.name, (0.0, 0.0, float(width), float(height)))]
        )
        return texts.get(pdf.name, ""), "ocr"
    except Exception:  # noqa: BLE001 - the text layer is the offline fallback
        with pymupdf.open(pdf) as document:
            return document.load_page(0).get_text("text") or "", "text-layer"


def keys_of(text: str) -> set[str]:
    keys = set()
    for pattern in PATTERNS:
        for match in pattern.finditer(text or ""):
            key = re.sub(r"\D", "", match.group(0))
            if len(key) >= MIN_DIGITS:
                keys.add(key)
    return keys


def families(per_doc: dict[str, set[str]]) -> list[list[str]]:
    parent = {name: name for name in per_doc}

    def find(item: str) -> str:
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    owner: dict[str, list[str]] = defaultdict(list)
    for name, keys in per_doc.items():
        for key in keys:
            owner[key].append(name)
    for docs in owner.values():
        for other in docs[1:]:
            left, right = find(docs[0]), find(other)
            if left != right:
                parent[right] = left

    groups: dict[str, list[str]] = defaultdict(list)
    for name in per_doc:
        groups[find(name)].append(name)
    return [sorted(group) for group in groups.values() if len(group) > 1]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("paths", nargs="+", help="PDF files or directories")
    parser.add_argument("--json", default="", help="write the result here")
    args = parser.parse_args()

    pdfs: list[Path] = []
    for raw in args.paths:
        path = Path(raw)
        pdfs.extend(sorted(path.glob("*.pdf")) if path.is_dir() else [path])
    if not pdfs:
        raise SystemExit("no PDF files found")

    per_doc: dict[str, set[str]] = {}
    sources: dict[str, str] = {}
    for pdf in pdfs:
        text, source = page1_text(pdf)
        per_doc[pdf.name] = keys_of(text)
        sources[pdf.name] = source
        print(f"{pdf.name}: {len(per_doc[pdf.name])} keys ({source})", flush=True)

    groups = families(per_doc)
    covered = sum(len(group) for group in groups)
    print(f"\n{len(groups)} families over {covered}/{len(per_doc)} documents")
    for group in sorted(groups, key=len, reverse=True):
        print("  [" + str(len(group)) + "] " + ", ".join(group))
    single = sorted(set(per_doc) - {name for group in groups for name in group})
    if single:
        print(f"\n{len(single)} documents stay alone (no shared identifier found)")

    if args.json:
        target = Path(args.json)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(
                {
                    "families": groups,
                    "singletons": single,
                    "keys": {name: sorted(keys) for name, keys in per_doc.items()},
                    "sources": sources,
                },
                ensure_ascii=False,
                indent=1,
            ),
            encoding="utf-8",
        )
        print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
