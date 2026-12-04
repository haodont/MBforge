"""One-time backfill of the document metadata fields (language / text layer /
family) and reduction of hand-written import titles to the publication number.

The diversity corpus was imported with descriptive titles such as
``WO2022111473A1 (English WO, scan) — family of TW202237124A``. Those facts now
live in columns: the text layer and language come from the same front-page probe
Extract runs (a scan's language from its publication jurisdiction), the family is
carried over from the title, and the title keeps only the publication number.

Idempotent: a second run re-probes the same facts and never clears a family it
cannot re-derive, nor rewrites an already-clean title.

Usage: uv run python scripts/backfill_document_facts.py [--dry-run]
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from mbforge.foundation.config import load_global_config
from mbforge.service.use_cases.documents.front_page import probe_front_page
from mbforge.service.use_cases.documents.library import LibraryStore

_TITLE_RE = re.compile(
    r"^(?P<pub>[A-Z]{2}\d+[A-Z]\d*)"
    r"(?:\s*\((?P<paren>[^)]*)\))?"
    r"(?:\s*—\s*family of\s*(?P<family>.+))?$"
)


def backfill(root: Path, *, dry_run: bool) -> int:
    store = LibraryStore.get(str(root))
    changed = 0
    for doc in store.list_documents():
        pdf_path = store.resolve_file(doc.doc_id)
        facts = (
            probe_front_page(pdf_path, reference=doc.title or doc.file_name)
            if pdf_path
            else {"language": "", "has_text_layer": None}
        )
        fields: dict = {
            "has_text_layer": facts["has_text_layer"],
            "language": facts["language"],
        }

        match = _TITLE_RE.match(doc.title.strip())
        if match and (match.group("paren") or match.group("family")):
            fields["title"] = match.group("pub")
            family = (match.group("family") or "").strip()
            if family:
                fields["family_of"] = family

        before = (doc.title, doc.language, doc.has_text_layer, doc.family_of)
        after = (
            fields.get("title", doc.title),
            fields["language"],
            fields["has_text_layer"],
            fields.get("family_of", doc.family_of),
        )
        if before == after:
            continue
        changed += 1
        print(f"{doc.doc_id[:12]}  {before}  ->  {after}")
        if not dry_run:
            store.update_document_metadata(doc.doc_id, fields)
    print(f"{changed} document(s) {'would change' if dry_run else 'updated'}")
    return changed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="print without writing")
    args = parser.parse_args()

    from mbforge.db.sqlite.repositories import create_repositories
    from mbforge.service.ports import configure_repository_factory

    configure_repository_factory(create_repositories)
    root = Path(load_global_config().library_root)
    backfill(root, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
