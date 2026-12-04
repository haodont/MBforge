"""Which other filing is the same invention: the printed priority numbers.

A patent family is one applicant filing one invention in several offices. The
members are different bytes, a different language and a different layout, and
each one would otherwise cost a full Extract pass; measured on the 54-document
MRGPRX2 sample, 30 of 54 documents belong to 13 families, so 30% of the corpus
is a second parse of text that is already in the library.

The link needs no metadata provider: every front page prints application and
priority numbers, and those are **digits**, so the check survives a language the
text reader cannot read at all — measured on KR20250121245A, whose Hangul prose
is unreadable but whose ``10-2025-0012099`` / ``10-2025-0121246`` are read
correctly, and on a Chinese-language ISR annex that names ``IL 292693 A``.

Two traps the shapes below encode, both costing a measurement round:

- ``\\b`` does not exist between a CJK character and a digit (both are ``\\w``),
  so ``美國63/680,833`` never matches a ``\\b``-anchored pattern — every shape
  uses ``(?<!\\d)`` / ``(?!\\d)`` instead;
- CN/TW print priorities as ``202311089453.1`` rather than ``62/123,456``, so a
  US/WO-only pattern set finds nothing on a Chinese filing.

Only **application and priority** shapes are accepted. A publication number
(``WO 2011092262 A1``, ``IL 292693 A``) is never a key: the search-report annex
on the last pages of a WO lists the family members of the *cited* documents, not
of the application itself, so treating those as this document's family would
link two unrelated inventions.

The last pages are scanned anyway (``_TAIL_PAGES``) because some offices print
the ``(30)`` priority data there and because scanning them is what proves the
annex's publication lists are not minted into keys. Measured on the corpus, the
tail adds no link that page 1 did not already give: 10 tail keys over 9
documents, every one either already on page 1 or an application number of a
different invention.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from mbforge.foundation.logger import get_logger

logger = get_logger(__name__)

#: Separator of the stored key list (digits only, so no digit can collide).
KEY_SEPARATOR = ","

#: Separator of the human-readable family label (publication identifiers).
LABEL_SEPARATOR = "/"

#: A key shorter than this is a date, a page number or a classification code.
MIN_KEY_DIGITS = 7

#: Native text this long is prose, not a scan; below it the page is read by OCR.
MIN_PAGE_CHARS = 80

#: Magic bytes every PDF starts with. Checked before handing the path to
#: pymupdf: a failed ``pymupdf.open`` raises without closing the handle it
#: already took, so a non-PDF left in the library could never be deleted on
#: Windows. Measured: a 11-byte ``pdf content`` fixture stayed locked.
_PDF_MAGIC = b"%PDF-"

#: Trailing pages scanned beside page 1: the ``(30)`` block and the ISR annex.
_TAIL_PAGES = 2

#: Render zoom for the OCR fallback (2.0 px/pt, the pipeline's layout zoom).
_OCR_ZOOM = 2.0

#: Application/priority shapes. Publication shapes are deliberately absent.
_PATTERNS = (
    # PCT application: PCT/IB2025/050873
    re.compile(r"PCT/[A-Z]{2}\d{4}/\d{6}", re.IGNORECASE),
    # US series: 63/680,833 (provisional), 19/183,555 (non-provisional). The
    # native text layer of a US publication interleaves spaces around the slash
    # (``( 21 ) Appl . No .: 17 / 334,872``), so both sides are optional.
    re.compile(r"(?<!\d)(?:6[0-9]|1[0-9]|2[0-9])\s?/\s?\d{3}\s?,?\s?\d{3}(?!\d)"),
    # CN application/priority: 202411170488.2, 202410169529.X
    re.compile(r"(?:19|20)\d{2}[12389]\s?\d{7}(?:\s?\.\s?[0-9Xx])?"),
    # JP application: 特願2025-32508, 特表2022-526330
    re.compile(r"(?:特願|特表)\s?((?:19|20)\d{2})\s?-\s?\d{4,6}"),
    # KR application: 10-2025-0012099
    re.compile(r"10-\s?(?:19|20)\d{2}\s?-\s?\d{6,7}"),
    # EP application: EP21165123.4
    re.compile(r"(?<!\d)EP\s?\d{2}\d{6}\.\d(?!\d)"),
    # TW application: 第114129980號
    re.compile(r"第?\s?(?:10[0-9]|11[0-4])\d{6}\s?號"),
)


def family_keys(text: str) -> set[str]:
    """Return the normalised application/priority keys printed in *text*.

    A key is the digits of a matched number, so ``特願2025-32508`` and
    ``2025-32508`` compare equal and an OCR that moved a space still links.
    """
    keys: set[str] = set()
    for pattern in _PATTERNS:
        for match in pattern.finditer(text or ""):
            key = re.sub(r"\D", "", match.group(0))
            if len(key) >= MIN_KEY_DIGITS:
                keys.add(key)
    return keys


def decode_keys(stored: str) -> set[str]:
    """Return the keys held in a stored ``family_keys`` column value."""
    return {part for part in (stored or "").split(KEY_SEPARATOR) if part}


def encode_keys(keys: Iterable[str]) -> str:
    """Return the ``family_keys`` column value for *keys* (sorted, stable)."""
    return KEY_SEPARATOR.join(sorted({key for key in keys if key}))


def _page_indexes(page_count: int) -> list[int]:
    """Page 1 plus up to :data:`_TAIL_PAGES` trailing pages, 0-based."""
    indexes = [0]
    for offset in range(_TAIL_PAGES):
        index = page_count - 1 - offset
        if 0 < index < page_count and index not in indexes:
            indexes.append(index)
    return indexes


def _ocr_keys(pdf_path: str | Path, indexes: list[int]) -> set[str]:
    """Read *indexes* with the production text reader (enrichment, never raises)."""
    try:
        import pymupdf

        from mbforge.service.pipeline.layout import parse as layout_parse
        from mbforge.service.ports import get_runtime

        keys: set[str] = set()
        with pymupdf.open(str(pdf_path)) as document:
            for index in indexes:
                page = document.load_page(index)
                image = layout_parse.render_page_rgb(page, _OCR_ZOOM)
                height, width = image.shape[:2]
                texts = get_runtime().ocr_page_text.read_text_in_boxes(
                    image, [("page", (0.0, 0.0, float(width), float(height)))]
                )
                keys |= family_keys(texts.get("page", ""))
        return keys
    except Exception as exc:  # noqa: BLE001 - family detection must not fail a run
        logger.warning("Family key OCR failed for %s: %s", pdf_path, exc)
        return set()


def probe_family_keys(pdf_path: str | Path, *, allow_ocr: bool = False) -> set[str]:
    """Return the application/priority keys of the PDF at *pdf_path*.

    The native text layer is read on every page; a page without one is handed to
    OCR only when *allow_ocr* is set, because the reader loads a model and must
    not block a request thread. A PDF that cannot be opened, or a page that
    cannot be read, yields fewer keys — never an error: family detection is an
    annotation, and a document with no keys is simply its own family.
    """
    native: dict[int, str] = {}
    try:
        with open(str(pdf_path), "rb") as handle:
            if handle.read(len(_PDF_MAGIC)) != _PDF_MAGIC:
                # Not a PDF: opening it would raise with the handle still held.
                logger.debug("Not a PDF, no family keys: %s", pdf_path)
                return set()
        import pymupdf

        with pymupdf.open(str(pdf_path)) as document:
            page_count = document.page_count
            if not page_count:
                return set()
            for index in _page_indexes(page_count):
                try:
                    native[index] = document.load_page(index).get_text("text") or ""
                except Exception as exc:  # noqa: BLE001 - one bad page, not the PDF
                    logger.debug(
                        "Could not read page %d of %s: %s", index, pdf_path, exc
                    )
                    native[index] = ""
    except Exception as exc:  # noqa: BLE001 - the probe must not fail the caller
        logger.warning("Family probe failed for %s: %s", pdf_path, exc)
        return set()

    keys: set[str] = set()
    unreadable: list[int] = []
    for index, text in native.items():
        if len(text.strip()) >= MIN_PAGE_CHARS:
            keys |= family_keys(text)
        else:
            unreadable.append(index)
    if unreadable and allow_ocr:
        keys |= _ocr_keys(pdf_path, sorted(unreadable))
    return keys


def publication_label(file_name: str) -> str:
    """Return the publication identifier of *file_name* (the stem)."""
    return Path(file_name or "").stem


def match_labels(
    keys: set[str], own_doc_id: str, rows: Iterable[dict[str, Any]]
) -> str:
    """Return the slash-joined publications in *rows* that share a key.

    Transitivity needs no extra hop: members of one family hold the same
    priority numbers, so intersecting with every other row already finds the
    whole group. Rows written by an earlier pass keep their own keys, which is
    why this reads ``family_keys`` rather than a derived family id.
    """
    return LABEL_SEPARATOR.join(
        sorted(
            {
                publication_label(str(row.get("file_name") or ""))
                for row in siblings(keys, own_doc_id, rows)
            }
        )
    )


def merge_labels(computed: str, stored: str, rows: Iterable[dict[str, Any]]) -> str:
    """Union the computed family with labels for publications not in the library.

    ``match_labels`` can only name rows the library holds, but a family is known
    from the printed numbers alone: a row may legitimately carry the label of a
    member that was never imported (``IL327903A/WO2021092264A1`` beside a single
    IL filing). Reacting to a newly imported document must not erase that
    knowledge, and a label that *is* a library row is recomputed rather than
    trusted, so a stale link to an imported document cannot survive.
    """
    known = {publication_label(str(row.get("file_name") or "")) for row in rows}
    external = {
        label
        for label in (stored or "").split(LABEL_SEPARATOR)
        if label and label not in known
    }
    computed_set = {label for label in (computed or "").split(LABEL_SEPARATOR) if label}
    return LABEL_SEPARATOR.join(sorted(computed_set | external))


def siblings(
    keys: set[str], own_doc_id: str, rows: Iterable[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Return the rows sharing a key with *keys*, excluding *own_doc_id*."""
    if not keys:
        return []
    return [
        row
        for row in rows
        if str(row.get("doc_id") or "") != own_doc_id
        and decode_keys(str(row.get("family_keys") or "")) & keys
    ]
