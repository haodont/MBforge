#!/usr/bin/env python
"""Derive the query fragments for a target from a corpus you already have.

A retrieval query does not have to be guessed: the patents you already hold name
their own classification codes, applicants and assay vocabulary on the front page.
This prints them, ready to paste into ``scripts/patent_search.py --cpc/--applicant``.

Read-only. Page 1 is read by the production OCR reader when the repository is
importable (falling back to the PDF text layer), the same path ``family_keys.py``
uses.

Usage::

    python docs/skills/patent-retrieval/corpus_terms.py <pdf dir> [--top 12]
"""

from __future__ import annotations

import argparse
import re
from collections import Counter
from pathlib import Path

from family_keys import page1_text

#: CPC/IPC symbols as printed on a front page, with or without a space.
CLASSIFICATION = re.compile(r"([A-H]\d{2}[A-Z])\s?(\d{1,4}/\d{2,6})")

#: Applicant fields, one per office: (71) 申请人 / (71) Applicant / (71) 出願人 /
#: (73) Assignee.
APPLICANT = (
    re.compile(r"\(71\)\s*(?:申请人|申請人)[:：]?\s*([^\n(（]{2,40})"),
    re.compile(r"\(71\)\s*Applicant[^:]*:\s*([^\n(]{2,60})", re.IGNORECASE),
    re.compile(r"\(71\)\s*出願人[^\n]{0,6}([^\n]{2,40})"),
    re.compile(r"\(73\)\s*Assignee[^:]*:\s*([^\n(]{2,60})", re.IGNORECASE),
)

#: The assay vocabulary our pipeline stores, so a retrieved patent can be checked
#: against what the library can actually read out. Word-bounded, because an
#: unbounded ``Ki`` matches half the words on a page.
ASSAY_HINT = re.compile(
    r"IC50|IC₅₀|EC50|\bKi\b|\bKd\b|Cmax|\bAUC\b|\bt1/2\b|MRGPRX2|MrgX2",
    re.IGNORECASE,
)

#: A classification symbol embedded in a name means the front page's two columns
#: were read across each other; cut the name there.
CLASS_IN_NAME = re.compile(r"[A-H]\d{2}[A-Z]\s?\d")

#: Address fragments captured when the front page's applicant line is broken
#: across two columns: the name sits on the other side, so drop the fragment.
ADDRESS_START = re.compile(
    r"^(?:SUITE|STE\.?|ROOM|LEVEL|FLOOR|P\.?O\.?BOX|C/O|ATTN)\b", re.IGNORECASE
)

#: The next field of the front page, or the start of the abstract, bleeding into a
#: captured name: two-column pages put them on the same text line.
STOPWORD = re.compile(
    r"\b(?:Related|Applicant|Inventors?|Assignee|pharmaceutical|formulations?"
    r"|comprising|wherein|Field|Background|Abstract)\b",
    re.IGNORECASE,
)

#: A Chinese organisation ends at its suffix; the registered address follows it.
CJK_ORG = re.compile(r"公司|有限|大学|大學|研究所|研究院|中心")

#: A trailing connector left behind by the cuts above.
TRAILING_CONNECTOR = re.compile(r"(?:[\s,]+(?:of|the|and|de|for))+$", re.IGNORECASE)

#: A company suffix is what distinguishes a name from an address on a front page.
COMPANY = re.compile(
    r"\b(?:INC|LTD|LIMITED|CORP|CORPORATION|COMPANY|GMBH|AG|SA|S\.A|PLC|LLC|LP"
    r"|UNIVERSITY|PHARMA|PHARMACEUTICALS?|BIOSCIENCES?|THERAPEUTICS?)\b"
    r"|公司|有限|大学|大學|研究所|研究院",
    re.IGNORECASE,
)


def clean_applicant(name: str) -> str:
    """Company name only: drop the address, the country code and column bleed."""
    name = re.split(CLASS_IN_NAME, name)[0]
    name = name.split("[")[0].split(";")[0]
    name = re.sub(r"[,;\s]+$", "", " ".join(name.split()))
    name = STOPWORD.split(name)[0].strip()
    organisation = CJK_ORG.search(name)
    if organisation:
        name = name[: organisation.end()]
    name = TRAILING_CONNECTOR.sub("", name).strip()
    parts = [part.strip() for part in name.split(",") if part.strip()]
    for index, part in enumerate(parts):
        if COMPANY.search(part):
            return ", ".join(parts[: index + 1])
    return parts[0] if parts else ""


def applicant_key(name: str) -> str:
    """Merge front-page variants of one applicant (truncation, spacing)."""
    return re.sub(r"[^A-Za-z\u4e00-\u9fff]", "", name)[:12].lower()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("path", help="directory of PDFs (or a single PDF)")
    parser.add_argument("--top", type=int, default=12)
    args = parser.parse_args()

    root = Path(args.path)
    pdfs = sorted(root.glob("*.pdf")) if root.is_dir() else [root]
    if not pdfs:
        raise SystemExit("no PDF files found")

    classes: Counter[str] = Counter()
    applicants: Counter[str] = Counter()
    assays: Counter[str] = Counter()
    for index, pdf in enumerate(pdfs, 1):
        text, _source = page1_text(pdf)
        for match in CLASSIFICATION.finditer(text or ""):
            classes[f"{match.group(1)}{match.group(2)}"] += 1
        for pattern in APPLICANT:
            for match in pattern.finditer(text or ""):
                name = clean_applicant(match.group(1))
                if (
                    len(name) > 3
                    and not name[0].isdigit()
                    and not ADDRESS_START.match(name)
                ):
                    applicants[name] += 1
        for match in ASSAY_HINT.finditer(text or ""):
            assays[match.group(0).upper()] += 1
        if index % 10 == 0:
            print(f"{index}/{len(pdfs)} front pages", flush=True)

    merged: Counter[str] = Counter()
    spellings: dict[str, str] = {}
    for name, count in applicants.items():
        key = applicant_key(name)
        merged[key] += count
        if key not in spellings or len(name) > len(spellings[key]):
            spellings[key] = name

    print(f"\n{pdfs[0].parent}: {len(pdfs)} documents\n")
    print("classification neighbourhood (--cpc):")
    for code, count in classes.most_common(args.top):
        print(f"  {code:14s} {count:3d} documents")
    print("\napplicants (--applicant):")
    for key, count in merged.most_common(min(args.top, 15)):
        print(f"  {spellings[key][:52]:52s} {count:3d}")
    print("\nassay vocabulary printed on page 1 (what the library can store):")
    for token, count in assays.most_common(10):
        print(f"  {token:10s} {count:3d}")

    codes = ",".join(code for code, _count in classes.most_common(6))
    top_applicant = spellings[merged.most_common(1)[0][0]] if merged else "<APPLICANT>"
    print(
        "\nsuggested call:\n"
        "  python scripts/patent_search.py --target <TARGET> \\\n"
        f"      --cpc {codes} \\\n"
        f'      --applicant "{top_applicant}" \\\n'
        "      --dry-run"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
