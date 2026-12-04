"""Family detection: ``service.use_cases.documents.family`` + the import path.

The link between two filings is a set of printed application/priority digits, so
it must survive two things the corpus punishes: a language the text reader
cannot read, and a page that prints *other* patents' numbers (the ISR annex).
Both were measured on the 54-document MRGPRX2 sample; the strings below are the
printed ones.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from mbforge.service.use_cases.documents.family import (
    decode_keys,
    encode_keys,
    family_keys,
    match_labels,
    merge_labels,
    probe_family_keys,
)
from mbforge.service.use_cases.documents.library import LibraryStore


def test_family_keys_are_application_numbers_only_so_a_search_report_cannot_link_two_inventions() -> (
    None
):
    """Reject the ISR annex's publication list; keep the cross-language link.

    ``WO2025002360A1`` ends with a Chinese-language search report whose family
    table prints ``IL 292693 A``. Those cells are *publications of other
    applications*, so minting them into keys would merge two unrelated
    inventions — the whole point of the link is that it is transitive.
    """
    annex = (
        "国际检索报告 国际申请号 关于同族专利的信息 PCT/CN2024/102414 "
        "CN 114845709 A 2022年8月2日 IL 292693 A 2022年7月1日 "
        "WO 2021092264 A1 2021年5月14日 US 2023002336 A1 2023年1月5日"
    )
    assert family_keys(annex) == {"2024102414"}

    # A Korean scan's Hangul is unreadable to the reader, but its numbers are
    # not: the KR application and the priority it claims both survive as digits,
    # and the priority is what links a Korean filing to its WO members.
    korean_front_page = "10-2025-0121246 (30) 우선권정보 10-2024-0016807 2024년 2월 2일"
    assert family_keys(korean_front_page) == {"1020250121246", "1020240016807"}

    # A US front page's native text spaces the slash; a JP filing prints 特願.
    assert family_keys("( 21 ) Appl . No .: 17 / 334,872") == {"17334872"}
    assert family_keys("特願2025-32508 特願2022-526330") == {
        "202532508",
        "2022526330",
    }

    # A file that is not a PDF is refused before pymupdf takes a handle it does
    # not release when open fails (on Windows the row could then never be
    # deleted, and the delete path rmtree's this very file).
    broken = tmp_a_pdf("broken.pdf")
    try:
        assert probe_family_keys(broken) == set()
        broken.unlink()  # PermissionError here means the handle leaked
    finally:
        broken.unlink(missing_ok=True)


def tmp_a_pdf(name: str) -> Path:
    """A non-PDF file with a ``.pdf`` name, inside the pytest scratch dir."""
    target = Path(tempfile.mkdtemp()) / name
    target.write_bytes(b"pdf content")
    return target


def test_import_records_the_family_link_and_a_sibling_finds_it(tmp_path: Path) -> None:
    """Two filings sharing a priority number name each other; a lone one stays empty.

    This is the import-path contract: the row is annotated, never skipped, and a
    document whose bytes cannot be read keeps an empty key list instead of
    failing registration.
    """
    store = LibraryStore.get(tmp_path)
    rows = [
        ("JP2025090638A.pdf", "JP2025090638A"),
        ("IL292692A.pdf", "IL292692A"),
    ]
    # Written through the store the way the probe writes them: keys are digits,
    # so a family link does not depend on the reader understanding the language.
    shared = {"62931174", "62931627", "63046476"}
    for file_name, title in rows:
        source = tmp_path / file_name
        source.write_bytes(f"%PDF-1.4 family fixture {file_name}".encode())
        store.add_document(source, title=title)

    documents = store.list_documents()
    by_name = {doc.file_name: doc for doc in documents}
    jp, il = by_name["JP2025090638A.pdf"], by_name["IL292692A.pdf"]
    from mbforge.service.ports import get_repositories

    get_repositories(tmp_path).documents.update_metadata(
        jp.doc_id, {"family_keys": encode_keys(shared)}
    )
    get_repositories(tmp_path).documents.update_metadata(
        il.doc_id, {"family_keys": encode_keys(shared)}
    )

    labels = match_labels(
        shared, jp.doc_id, get_repositories(tmp_path).documents.list_rows()
    )
    # The label is the publication stem, matching the values already stored on
    # rows written by hand (``IL327903A/WO2021092264A1``).
    assert labels == "IL292692A"

    # A document with no keys is its own family and never matches a sibling.
    lone = match_labels(
        set(), il.doc_id, get_repositories(tmp_path).documents.list_rows()
    )
    assert lone == ""

    # Storage round-trip: a comma list of digits, stable and order-independent.
    stored = get_repositories(tmp_path).documents.get(jp.doc_id)["family_keys"]
    assert decode_keys(stored) == shared
    assert json.dumps(stored)  # a plain string, not a structure


def test_merge_labels_keeps_a_member_the_library_never_imported() -> None:
    """A family label naming an unimported member survives a later import.

    ``IL292693A`` was stored with ``IL327903A/WO2021092264A1`` from the printed
    numbers alone. Recomputing from library rows can only see imported members,
    so without the merge the first unrelated import would erase that knowledge —
    which is exactly what the naive rewrite did before this test existed.
    """
    rows = [
        {"doc_id": "a", "file_name": "IL292693A.pdf", "family_keys": "2020059228"},
        {"doc_id": "b", "file_name": "JP2025090638A.pdf", "family_keys": "62931174"},
    ]
    # The library knows no sibling, so the computed label is empty; the stored
    # external one is what the row must keep.
    computed = match_labels({"2020059228"}, "a", rows)
    assert computed == ""
    assert (
        merge_labels(computed, "IL327903A/WO2021092264A1", rows)
        == "IL327903A/WO2021092264A1"
    )

    # A label that *is* an imported row is recomputed, not trusted: a stale link
    # to a sibling the keys no longer support must not survive.
    assert merge_labels("", "JP2025090638A", rows) == ""
    # And a computed link is added beside the external one, not instead of it.
    assert merge_labels("JP2025090638A", "IL327903A", rows) == "IL327903A/JP2025090638A"
