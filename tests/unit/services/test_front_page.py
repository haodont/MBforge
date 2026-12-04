"""Front-page facts: ``service.use_cases.documents.front_page``.

Covers the script census that names a language, the jurisdiction rule that
names a scan's language (its OCR is garbage, not evidence), and the probe's
scan/text-layer boundary on real PDFs.
"""

from __future__ import annotations

from pathlib import Path

from mbforge.service.use_cases.documents.front_page import (
    classify_language,
    probe_front_page,
    publication_language,
)

_ENGLISH_PROSE = (
    "United States Patent Application Publication. "
    "The present invention relates to compounds useful as antagonists of the "
    "MRGPRX2 receptor, and to pharmaceutical compositions comprising them. "
    "In one embodiment the compound is selected from the group consisting of "
    "the examples described below, each of which was prepared and assayed for "
    "its ability to inhibit receptor activation in a calcium flux assay. "
) * 3


def _text_pdf(path: Path) -> Path:
    import pymupdf

    with pymupdf.open() as doc:
        page = doc.new_page(width=612, height=792)
        page.insert_textbox(pymupdf.Rect(72, 72, 540, 720), _ENGLISH_PROSE, fontsize=10)
        doc.save(str(path))
    return path


def _scan_pdf(path: Path) -> Path:
    import pymupdf

    with pymupdf.open() as doc:
        page = doc.new_page(width=612, height=792)
        pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 200))
        pixmap.clear_with(90)
        page.insert_image(page.rect, pixmap=pixmap)
        doc.save(str(path))
    return path


def test_classify_language_names_the_dominant_script_not_a_stray_glyph() -> None:
    assert classify_language(_ENGLISH_PROSE) == "en"
    assert classify_language("化合物及其制备方法和应用" * 6) == "zh"
    assert classify_language("本発明は化合物に関するものである" * 6) == "ja"
    assert classify_language("화합물 및 이의 제조 방법" * 6) == "ko"
    # A Japanese page carries Han too; kana must win over the ideographs.
    assert classify_language("化合物" * 20 + "に関するものである" * 6) == "ja"
    # A publisher code in a Chinese page must not flip it to English.
    assert classify_language("发明专利申请公布号" * 6 + "CN119504738A") == "zh"
    assert classify_language("CN119504738A") == ""
    assert classify_language("") == ""
    assert publication_language("KR20250121245A") == "ko"
    assert publication_language("TW202623812A") == "zh-Hant"
    assert publication_language("IL292693A") == "he"
    assert publication_language("not-a-publication") == ""


def test_probe_separates_a_prose_front_page_from_an_image_only_scan(
    tmp_path: Path,
) -> None:
    prose = probe_front_page(_text_pdf(tmp_path / "prose.pdf"))
    assert prose == {"language": "en", "has_text_layer": True}

    # A scan has no native text and its OCR is not evidence of language: the
    # publication jurisdiction names it instead.
    scan = probe_front_page(
        _scan_pdf(tmp_path / "scan.pdf"), reference="KR20250121245A"
    )
    assert scan == {"language": "ko", "has_text_layer": False}

    # An unmapped jurisdiction on a scan stays unknown, not guessed.
    blank = probe_front_page(_scan_pdf(tmp_path / "blank.pdf"))
    assert blank == {"language": "", "has_text_layer": False}

    # A native Chinese front page censuses as Han; the jurisdiction refines
    # the script so a CN filing and a CN scan carry the same tag.
    han_pdf = tmp_path / "han.pdf"
    import pymupdf

    with pymupdf.open() as doc:
        page = doc.new_page(width=612, height=792)
        page.insert_textbox(
            pymupdf.Rect(72, 72, 540, 720),
            "发明专利申请公布号说明书" * 60,
            fontsize=10,
            fontname="china-s",
        )
        doc.save(str(han_pdf))
    assert probe_front_page(han_pdf, reference="CN120118069A") == {
        "language": "zh-Hans",
        "has_text_layer": True,
    }


def test_a_scan_whose_body_is_english_is_english_not_its_offices_language(
    tmp_path: Path,
) -> None:
    """IL292693A: an Israeli filing printed in English must not be tagged ``he``.

    The jurisdiction rule says an Israeli publication is Hebrew, and the real
    document disproves it: ``IL 292693 A`` is the English PCT national-phase text
    (86,278 Latin characters, one Hebrew title line). English prose is the only
    language property a scan's OCR preserves, so it overrides the office guess —
    and a body that is *not* English prose must leave the guess untouched, or
    every CN/KR/TW scan would silently become ``en``.
    """
    scan = _scan_pdf(tmp_path / "il.pdf")
    english_body = _ENGLISH_PROSE
    assert probe_front_page(scan, reference="IL292693A", body_text=english_body) == {
        "language": "en",
        "has_text_layer": False,
    }

    # Non-English bodies keep the office's language: the garbled Korean OCR of
    # KR20250121245A is Latin-heavy (office codes, IUPAC names) but carries no
    # English sentences.
    korean_garbage = (
        "1P 37/08(2018.01) C07C 311/39(2013.01) C07D 241/20(2013.01) "
        "(72) 圣入1715，303（）召异318（） 1300，201 2410 (，)"
    ) * 3
    assert probe_front_page(
        scan, reference="KR20250121245A", body_text=korean_garbage
    ) == {"language": "ko", "has_text_layer": False}

    # A body too short to judge does not flip anything.
    assert probe_front_page(scan, reference="IL292693A", body_text="The") == {
        "language": "he",
        "has_text_layer": False,
    }
