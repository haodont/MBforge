#!/usr/bin/env python
"""Find the patents of a target on EPO OPS, collapsed to DOCDB families.

The workbench has no network capability, and the usual sources are not usable
from this host (patents.google.com is unreachable, patft.uspto.gov is retired).
ops.epo.org answers, so this script speaks OPS: it builds a CQL query from a
target name plus classification codes, pages through published-data/search, and
writes one row per DOCDB family instead of one row per publication - the point
being that a family is one invention filed several times, and downloading and
parsing every member is the waste documented in
docs/family-duplicate-detection.md.

Credentials (never stored in the repository):

    export EPO_OPS_KEY=...      # free registration at https://developers.epo.org
    export EPO_OPS_SECRET=...
    # or: --credentials path/to/ops.json  with {"key": "...", "secret": "..."}

Usage:

    # what would be asked (no network, no credentials needed)
    python scripts/patent_search.py --target MRGPRX2 --dry-run

    # ask, collapse families, write a candidate list
    python scripts/patent_search.py --target MRGPRX2 --out .tmp/mrgprx2-candidates.csv

    # also emit the publication numbers, to fetch PDFs by hand and import them
    python scripts/patent_search.py --target MRGPRX2 --numbers-out .tmp/mrgprx2-numbers.txt

The classification codes default to the ones the 54-document sample corpus prints
on its own front pages (measured 2026-11-16), so the query is derived from data
rather than guessed. The CQL shape is printed by --dry-run: OPS CQL syntax is not
exercised here without a key, so the first live run is the moment to correct it.
"""

from __future__ import annotations

import argparse
import base64
import csv
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

OPS_BASE = "https://ops.epo.org/3.2"
TOKEN_URL = OPS_BASE + "/auth/accesstoken"
SEARCH_URL = OPS_BASE + "/rest-services/published-data/search"
BIBLIO_PREFIX = OPS_BASE + "/rest-services/published-data/publication/docdb/"

#: Classification neighbourhood measured on the sample corpus' front pages, most
#: frequent first. A target's patents sit in the same neighbourhood.
DEFAULT_CPC = (
    "C07D471/04",
    "C07D401/12",
    "C07D487/04",
    "C07D401/14",
    "A61K31/519",
    "A61P37/08",
    "A61P17/00",
    "A61P29/00",
)

DEFAULT_TERMS = ("MRGPRX2", "MrgX2", "MAS-related G protein-coupled receptor X2")

#: OPS pages 100 records per request.
PAGE_SIZE = 100


def build_cql(
    terms: list[str],
    classes: list[str],
    applicants: list[str] | None = None,
    date_range: str = "",
) -> str:
    """Compose the CQL query: any term, any class, optional applicant and dates."""
    parts = []
    if terms:
        quoted = " or ".join(f'txt="{term}"' for term in terms)
        parts.append(f"({quoted})")
    if classes:
        clauses = " or ".join(f"cpc={code}" for code in classes)
        parts.append(f"({clauses})")
    if applicants:
        quoted = " or ".join(f'pa="{name}"' for name in applicants)
        parts.append(f"({quoted})")
    if date_range:
        parts.append(f'pd within "{date_range}"')
    return " and ".join(parts)


def credentials(args: argparse.Namespace) -> tuple[str, str]:
    key = os.environ.get("EPO_OPS_KEY", "")
    secret = os.environ.get("EPO_OPS_SECRET", "")
    if args.credentials:
        payload = json.loads(Path(args.credentials).read_text(encoding="utf-8"))
        key = payload.get("key", key)
        secret = payload.get("secret", secret)
    if not key or not secret:
        raise SystemExit(
            "OPS credentials missing: set EPO_OPS_KEY / EPO_OPS_SECRET, or pass "
            '--credentials with {"key": ..., "secret": ...}'
        )
    return key, secret


def request_json(
    url: str,
    *,
    token: str = "",
    headers: dict[str, str] | None = None,
    cache_dir: Path | None = None,
    attempts: int = 4,
    pause: float = 0.5,
) -> Any:
    """GET *url* as JSON, with OPS throttling handled and every answer cached.

    OPS answers 403 both for a bad token and for an exceeded quota; the
    X-Throttling-Control header says which, so a spent quota backs off instead of
    looking like an authentication failure.
    """
    import httpx

    cache_path = None
    if cache_dir is not None:
        digest = base64.urlsafe_b64encode(url.encode()).decode()[:120]
        cache_path = cache_dir / f"{digest}.json"
        if cache_path.exists():
            return json.loads(cache_path.read_text(encoding="utf-8"))

    merged = {"Accept": "application/json", **(headers or {})}
    if token:
        merged["Authorization"] = f"Bearer {token}"

    last_error = ""
    for attempt in range(attempts):
        response = httpx.get(url, headers=merged, timeout=60.0)
        if response.status_code == 200:
            payload = response.json()
            if cache_path is not None:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(
                    json.dumps(payload, ensure_ascii=False), encoding="utf-8"
                )
            return payload
        last_error = f"{response.status_code}: {response.text[:200]}"
        if response.status_code in (403, 429):
            throttling = response.headers.get("X-Throttling-Control", "")
            time.sleep(pause * (2**attempt) + 1.0)
            last_error = f"{last_error} ({throttling})"
            continue
        if response.status_code >= 500:
            time.sleep(pause * (2**attempt))
            continue
        break
    raise RuntimeError(f"OPS request failed for {url}: {last_error}")


def fetch_token(key: str, secret: str) -> str:
    import httpx

    basic = base64.b64encode(f"{key}:{secret}".encode()).decode()
    response = httpx.post(
        TOKEN_URL,
        headers={
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        content=b"grant_type=client_credentials",
        timeout=30.0,
    )
    if response.status_code != 200:
        raise SystemExit(
            f"OPS token refused ({response.status_code}): {response.text[:200]}\n"
            "Check EPO_OPS_KEY / EPO_OPS_SECRET - a free key is issued at "
            "https://developers.epo.org."
        )
    return response.json()["access_token"]


def split_publication(number: str) -> tuple[str, str, str]:
    """CC.NUMBER.KIND -> (country, doc-number, kind) for the biblio path."""
    country, _, rest = number.partition(".")
    doc_number, _, kind = rest.partition(".")
    return country, doc_number, kind or "A1"


#: Publication numbers as copied out of a search UI: WO2021092240A1,
#: US-20240366606-A1, CN119504738A, EP.4014358.A1, JP2025-90638A.
NUMBER_SHAPE = re.compile(r"^([A-Z]{2})(\d[0-9A-Z]{3,13}?)([A-Z]\d?)?$", re.IGNORECASE)


def parse_numbers(lines: list[str]) -> tuple[list[dict[str, str]], list[str]]:
    """Normalise a hand-exported number list into one row per publication.

    Returns the parsed rows and the lines that could not be read, so a caller can
    report them instead of silently dropping half a batch.
    """
    rows: list[dict[str, str]] = []
    rejected: list[str] = []
    for line in lines:
        cleaned = line.split("#", 1)[0].strip()
        if not cleaned:
            continue
        # Separators are typed differently in every UI: US-2024/0366606-A1,
        # KR 10-2024-0196154, EP.4014358.A1. Strip them, then split country,
        # number and kind; the leading country code keeps that unambiguous.
        compact = re.sub(r"[^A-Za-z0-9]", "", cleaned).upper()
        match = NUMBER_SHAPE.match(compact)
        if not match:
            rejected.append(cleaned)
            continue
        country, doc_number, kind = match.groups()
        rows.append(
            {
                "input": cleaned,
                "country": country.upper(),
                "number": doc_number.upper(),
                "kind": (kind or "").upper(),
                "docdb": f"{country.upper()}.{doc_number.upper()}.{(kind or '').upper()}".rstrip(
                    "."
                ),
            }
        )
    return rows, rejected


def publication_of(reference: dict[str, Any]) -> str:
    """CC.NUMBER.KIND from a DOCDB publication-reference block."""
    for document in _as_list(reference.get("document-id")):
        if document.get("@document-id-type") != "docdb":
            continue
        country = (document.get("country") or {}).get("$", "")
        doc_number = (document.get("doc-number") or {}).get("$", "")
        kind = (document.get("kind") or {}).get("$", "")
        if country and doc_number:
            return f"{country}.{doc_number}.{kind}".rstrip(".")
    return ""


def search_hits(
    cql: str,
    token: str,
    *,
    pages: int,
    cache_dir: Path,
) -> list[dict[str, str]]:
    """All hits of the query, one entry per publication reference."""
    hits: list[dict[str, str]] = []
    for page in range(pages):
        start = page * PAGE_SIZE + 1
        stop = start + PAGE_SIZE - 1
        url = SEARCH_URL + "?q=" + quote(cql, safe="")
        payload = request_json(
            url, token=token, headers={"Range": f"{start}-{stop}"}, cache_dir=cache_dir
        )
        biblio_search = payload.get("ops:world-patent-data", {}).get(
            "ops:biblio-search", {}
        )
        references = _as_list(
            biblio_search.get("ops:search-result", {}).get("ops:publication-reference")
        )
        if not references:
            break
        for reference in references:
            hits.append(
                {
                    "publication": publication_of(reference),
                    "family_id": reference.get("@family-id", ""),
                }
            )
        total = int(biblio_search.get("@total-result-count", 0) or 0)
        if stop >= total:
            break
    return hits


def biblio(number: str, token: str, cache_dir: Path) -> dict[str, str]:
    """Title, applicants and filing date for one publication (best effort)."""
    country, doc_number, kind = split_publication(number)
    if not (country and doc_number):
        return {}
    url = f"{BIBLIO_PREFIX}{country}.{doc_number}.{kind}/biblio"
    try:
        payload = request_json(url, token=token, cache_dir=cache_dir)
    except RuntimeError:
        return {}
    exchange = payload.get("ops:world-patent-data", {}).get("exchange-documents", {})
    documents = _as_list(
        exchange.get("exchange-document") if isinstance(exchange, dict) else None
    )
    if not documents:
        return {}
    document = documents[0]
    bibliographic = document.get("bibliographic-data", {})
    title = ""
    for candidate in _as_list(bibliographic.get("invention-title")):
        if candidate.get("@lang") in ("en", None):
            title = candidate.get("$", "")
            break
    applicants = []
    for party in _as_list(
        bibliographic.get("parties", {}).get("applicants", {}).get("applicant")
    ):
        name = party.get("applicant-name", {}).get("name", {}).get("$", "")
        if name:
            applicants.append(name)
    filing = ""
    for entry in _as_list(
        bibliographic.get("application-reference", {}).get("document-id")
    ):
        if entry.get("@document-id-type") == "docdb":
            filing = (entry.get("date") or {}).get("$", "")
    return {"title": title, "applicants": "; ".join(applicants), "filing": filing}


def _as_list(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


def collapse(hits: list[dict[str, str]]) -> list[dict[str, str]]:
    """One row per DOCDB family; a hit without a family id stands alone."""
    families: dict[str, list[str]] = {}
    for hit in hits:
        key = hit["family_id"] or hit["publication"]
        families.setdefault(key, []).append(hit["publication"])
    return [
        {"family_id": key, "members": ";".join(sorted(set(members)))}
        for key, members in families.items()
    ]


def normalise_number_file(args: argparse.Namespace) -> int:
    """Offline mode: a browsed/exported number list -> canonical CSV.

    No network and no credentials: this is the path that works before an OPS key
    exists. Numbers a UI exported in any shape are normalised to ``CC.NUMBER.KIND``
    so the family check and the import step see one form.
    """
    source = Path(args.numbers)
    lines = source.read_text(encoding="utf-8").splitlines()
    rows, rejected = parse_numbers(lines)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=["input", "country", "number", "kind", "docdb"]
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(row)

    print(f"{len(rows)} numbers parsed, {len(rejected)} rejected")
    print(f"wrote {out}")
    if args.numbers_out:
        target = Path(args.numbers_out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "\n".join(row["docdb"] for row in rows) + "\n", encoding="utf-8"
        )
        print(f"wrote {target}")
    for line in rejected:
        print(f"  unparsed: {line!r}")
    return 0 if not rejected else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", default="", help="comma-separated text terms")
    parser.add_argument(
        "--cpc",
        default="",
        help="comma-separated classification codes (default: corpus set)",
    )
    parser.add_argument(
        "--applicant", default="", help="comma-separated applicant names"
    )
    parser.add_argument(
        "--date-range", default="", help='OPS date range, for example "2020 2026"'
    )
    parser.add_argument("--pages", type=int, default=5, help="100 hits per page")
    parser.add_argument(
        "--no-biblio", dest="biblio", action="store_false", default=True
    )
    parser.add_argument("--out", default="ops-candidates.csv")
    parser.add_argument("--numbers-out", default="")
    parser.add_argument(
        "--numbers",
        default="",
        help="normalise a hand-exported number list instead of querying OPS",
    )
    parser.add_argument("--cache-dir", default=".tmp/ops-cache")
    parser.add_argument("--credentials", default="")
    parser.add_argument("--dry-run", action="store_true", help="print the CQL and exit")
    parser.add_argument(
        "--pause", type=float, default=0.4, help="seconds between calls"
    )
    args = parser.parse_args()

    if args.numbers:
        return normalise_number_file(args)

    terms = [
        term.strip()
        for term in (args.target or ",".join(DEFAULT_TERMS)).split(",")
        if term.strip()
    ]
    classes = [
        code.strip()
        for code in (args.cpc or ",".join(DEFAULT_CPC)).split(",")
        if code.strip()
    ]
    applicants = [name.strip() for name in args.applicant.split(",") if name.strip()]
    cql = build_cql(terms, classes, applicants, args.date_range)

    if args.dry_run:
        print("CQL:")
        print(cql)
        print("\nURL:")
        print(f"{SEARCH_URL}?q={quote(cql, safe='')}")
        return 0

    key, secret = credentials(args)
    cache_dir = Path(args.cache_dir)
    token = fetch_token(key, secret)
    hits = search_hits(cql, token, pages=args.pages, cache_dir=cache_dir)
    print(f"{len(hits)} publication references", flush=True)

    rows = collapse(hits)
    print(f"{len(rows)} DOCDB families", flush=True)

    if args.biblio:
        for index, row in enumerate(rows, 1):
            member = row["members"].split(";")[0]
            info = biblio(member, token, cache_dir)
            row.update({"representative": member, **info})
            time.sleep(args.pause)
            if index % 20 == 0:
                print(f"  biblio {index}/{len(rows)}", flush=True)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fields = ["family_id", "representative", "title", "applicants", "filing", "members"]
    with out.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    print(f"wrote {out}")

    if args.numbers_out:
        numbers = Path(args.numbers_out)
        numbers.parent.mkdir(parents=True, exist_ok=True)
        unique = sorted(
            {member for row in rows for member in row["members"].split(";")}
        )
        numbers.write_text("\n".join(unique) + "\n", encoding="utf-8")
        print(f"wrote {numbers} (one publication number per line)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
