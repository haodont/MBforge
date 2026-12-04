"""Front-page facts: does the PDF carry a text layer, and in what language.

``has_text_layer`` is read off page 1's native text with the same character
threshold the pipeline uses to call a page prose.

Language has two sources, because a scan's OCR is not trustworthy evidence of
language: the Chinese-centric reader turns Korean and English front pages into
stray Han glyphs. A PDF with a native text layer is classified by a script
census over that text; a scan is classified by its publication's jurisdiction
(``KR`` → Korean, ``TW`` → traditional Chinese, …), since a patent publication
is printed in its office's language. An unmapped jurisdiction on a scan stays
unknown rather than guessed from garbage OCR.

One correction to the jurisdiction rule: an office may publish a **translation**.
``IL292693A`` is an Israeli national-phase filing whose body is the English PCT
text (measured: 86,278 Latin characters and not one Hebrew character beyond a
single title line), yet its office prints Hebrew. English prose is the one
language property that a scan's mangled OCR still preserves, so a caller that
has the extracted body (the Extract stage) passes it in and English prose
overrides the office's language. A garbled body cannot fake the function-word
density, and a body too short to judge leaves the office's guess alone.

``family_of`` is deliberately not derived here: a family claim needs the
priority keys of another filing, which is the patent-retrieval work, not a
property of this PDF's own front page.
"""

from __future__ import annotations

import re
from pathlib import Path

from mbforge.foundation.config import load_global_config
from mbforge.foundation.logger import get_logger

logger = get_logger(__name__)

#: A script must appear at least this often before it names the language, so a
#: stray glyph or a publisher code in an otherwise Latin page cannot flip it.
_MIN_SCRIPT_CHARS = 12

#: Publication jurisdiction → the language its office publishes in.
_JURISDICTION_LANGUAGE = {
    "KR": "ko",
    "JP": "ja",
    "CN": "zh-Hans",
    "TW": "zh-Hant",
    "HK": "zh-Hant",
    "IL": "he",
    "US": "en",
    "EP": "en",
    "WO": "en",
    "GB": "en",
    "DE": "de",
    "FR": "fr",
}

_PUBLICATION_RE = re.compile(r"^([A-Z]{2})\d")


def classify_language(text: str) -> str:
    """Return a language code from the script census of *text* ("" = unknown).

    Hangul names Korean, kana Japanese, Han ideographs Chinese, Hebrew Hebrew
    and Latin English; the checks run in that order because a Japanese page
    carries Han too and a Korean page may carry a little Hanja.
    """
    hangul = sum(1 for ch in text if "가" <= ch <= "힣")
    if hangul >= _MIN_SCRIPT_CHARS:
        return "ko"
    kana = sum(1 for ch in text if "぀" <= ch <= "ヿ")
    if kana >= _MIN_SCRIPT_CHARS:
        return "ja"
    han = sum(1 for ch in text if "一" <= ch <= "鿿")
    if han >= _MIN_SCRIPT_CHARS:
        return "zh"
    hebrew = sum(1 for ch in text if "֐" <= ch <= "׿")
    if hebrew >= _MIN_SCRIPT_CHARS:
        return "he"
    latin = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    if latin >= _MIN_SCRIPT_CHARS:
        return "en"
    return ""


def publication_language(reference: str) -> str:
    """Return the publishing language of a publication number, or ``""``."""
    match = _PUBLICATION_RE.match(reference.strip())
    return _JURISDICTION_LANGUAGE.get(match.group(1), "") if match else ""


#: English function words. Their density names *English prose*, which is the one
#: language property a mangled OCR still preserves: a garbled CJK page turns into
#: Han glyph noise, never into coherent ``the/of/and`` sentences.
_ENGLISH_FUNCTION_WORDS = re.compile(
    r"\b(?:the|of|and|to|in|is|are|was|were|with|for|that|this|which|from|been|"
    r"has|have|not|may|can|said|wherein|compound|compounds|acid|alkyl|hydrogen|"
    r"substituted|optionally|group|consisting)\b",
    re.IGNORECASE,
)

#: Function words per 1000 characters that name English prose. Measured over the
#: 17-document library: English bodies score 20.2-30.1, every CJK body (which
#: carries Latin only in applicant names, IUPAC names and office codes) scores
#: <=0.28, and the Korean scan's garbled OCR scores 0.17. The threshold sits
#: between the two clusters with >20x margin on either side.
_ENGLISH_PROSE_FLOOR = 5.0


def is_english_prose(text: str) -> bool:
    """Return whether *text* is English prose by function-word density.

    Used only to *refine* a scan's jurisdiction-based language: an Israeli
    national-phase filing is printed in Hebrew by its office but this corpus' IL
    member is the English PCT text (measured: 86,278 Latin characters, 0 Hebrew
    beyond one title line), so calling it ``he`` would tell a later reader that
    the station cannot read it when it in fact can. A page with too little text
    to judge returns ``False`` — the jurisdiction guess then stands.
    """
    if len(text) < _MIN_SCRIPT_CHARS:
        return False
    hits = len(_ENGLISH_FUNCTION_WORDS.findall(text))
    return hits * 1000.0 / len(text) >= _ENGLISH_PROSE_FLOOR


def probe_front_page(
    pdf_path: str | Path, reference: str = "", body_text: str = ""
) -> dict:
    """Return ``{"language", "has_text_layer"}`` for the PDF at *pdf_path*.

    *reference* is the publication number (title or file name); it names the
    language of a scan, whose OCR cannot be trusted for that. A PDF that cannot
    be opened yields unknown facts rather than failing the run that called this.

    *body_text* is the document's own extracted prose when the caller has it
    (the Extract stage does). A scan is otherwise classified by its office's
    language, which is wrong whenever the office publishes translations — an IL
    national-phase filing carries the English PCT text. English prose is the one
    property that survives a scan's OCR, so it overrides the jurisdiction guess;
    a garbled body cannot fake it, and a body too short to judge leaves the guess
    alone rather than inventing a language.
    """
    import pymupdf

    native = ""
    try:
        with pymupdf.open(str(pdf_path)) as document:
            if document.page_count:
                native = document.load_page(0).get_text("text").strip()
    except Exception as exc:  # noqa: BLE001 - a probe must not fail extraction
        logger.warning("Front-page probe failed for %s: %s", pdf_path, exc)
        return {"language": publication_language(reference), "has_text_layer": None}

    threshold = load_global_config().moldet.text_page_char_threshold
    has_text_layer = len(native) >= threshold
    if has_text_layer:
        language = classify_language(native)
    elif is_english_prose(body_text):
        # A scan whose prose is English is English whatever its office prints.
        language = "en"
    else:
        language = publication_language(reference)
    # The census sees Han but not script; the jurisdiction knows whether the
    # office publishes simplified or traditional.
    if language == "zh":
        language = publication_language(reference) or "zh"
    return {"language": language, "has_text_layer": has_text_layer}
