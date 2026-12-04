"""Bind activity readings whose table row prints the compound's structure.

A patent often prints its activity table with a structure column: the row label
(``Ex. 41``, ``E041``) is in the first column, the values in the next ones, and
the compound's drawing in the row itself. The layout producer masks that drawing
before cell OCR and leaves a ``[MOL:n]`` token in the cell, so the table text
alone still says which row held which drawing.

The token is resolved by :mod:`mbforge.service.pipeline.layout.drawing_tokens` —
the same ownership and page-wide numbering the producer masked with, recomputed
from the stored evidence. A paragraph's inline drawings go through that one
resolver too, so a table cell and a sentence never disagree about what a token
names.

Two guards keep this from inventing links:

* a reading is only bound when its own row holds exactly one token, so a row
  with two structure columns does not say which drawing it measured;
* a molecule id is only used when the molecule pass actually produced one.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from mbforge.domain.evidence import SourceEvidence
from mbforge.service.pipeline.activity.normalization import normalize_reference_label
from mbforge.service.pipeline.layout.drawing_tokens import evidence_tokens

_TOKEN_RE = re.compile(r"\[MOL:(\d+)\]")


def table_row_tokens(table_text: str) -> list[str]:
    """The ``[MOL:n]`` tokens of *table_text*, one entry per row, top-to-bottom.

    A row that prints no token contributes nothing; a row that prints several is
    ambiguous and is reported as such by :func:`bind_table_rows`. The order of
    the returned tokens is the document's row order, which is also the order in
    which the layout producer numbered them.
    """
    tokens: list[str] = []
    for line in table_text.splitlines():
        if not line.strip().startswith("|"):
            continue
        found = _TOKEN_RE.findall(line)
        if len(found) != 1:
            # No structure in this row, or more than one: not a bindable row.
            tokens.append("" if not found else "|".join(found))
            continue
        tokens.append(f"[MOL:{found[0]}]")
    return tokens


def token_molecules(
    *,
    page_rows: Sequence[SourceEvidence],
    table_evidence_id: str,
    table_text: str,
    mol_by_evidence: Mapping[str, str],
) -> dict[str, str]:
    """Map each ``[MOL:n]`` token this table prints to its molecule id.

    The token is resolved by the same ownership and numbering the producer
    masked with (:mod:`mbforge.service.pipeline.layout.drawing_tokens`), so a
    token names its own drawing rather than whichever one a positional sort
    reaches. A drawing the table holds but the text never names simply carries
    an unprinted token and is left out — the named rows still bind.
    """
    printed = {token for token in table_row_tokens(table_text) if token}
    spans = [
        span
        for page_spans in evidence_tokens(page_rows).values()
        for span in page_spans
        if span.region == table_evidence_id
    ]
    return {
        span.token: mol_by_evidence[span.molecule]
        for span in spans
        if span.token in printed and span.molecule in mol_by_evidence
    }


def row_label_tokens(table_text: str) -> dict[str, str]:
    """Map each row's printed designation to the token printed beside it.

    The activity table prints the compound's number and its drawing on the same
    row (``| E041 | [MOL:5] | 8.7 |``), which is the document's own statement of
    which structure the row measured — no row-order arithmetic and no reliance
    on the parser's row index.

    A row with no token, or with more than one, is skipped: that row does not
    say which of its drawings was measured. The first cell that normalizes to a
    designation key is the label; a merged header cell does not.
    """
    labels: dict[str, str] = {}
    for line in table_text.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        tokens = [match for cell in cells for match in _TOKEN_RE.findall(cell)]
        if len(tokens) != 1:
            continue
        token = f"[MOL:{tokens[0]}]"
        for cell in cells:
            if not cell or _TOKEN_RE.search(cell):
                continue
            key = normalize_reference_label(cell).key
            if key:
                labels.setdefault(key, token)
                break
    return labels


def bind_table_rows(
    *,
    page_rows: Sequence[SourceEvidence],
    table_text: str,
    table_evidence_id: str,
    mol_by_evidence: Mapping[str, str],
    measurements: Sequence[Mapping[str, Any]],
) -> int:
    """Attach ``mol_id`` to the readings of structure-column table rows in place.

    A reading is in a structure row when its ``evidence_ids`` name this table and
    the designation the row printed is printed beside a drawing on that row.
    Every reading of that row gets the same molecule — a row can carry several
    metrics for one compound. Returns how many readings were bound.
    """
    mapping = token_molecules(
        page_rows=page_rows,
        table_evidence_id=table_evidence_id,
        table_text=table_text,
        mol_by_evidence=mol_by_evidence,
    )
    if not mapping:
        return 0
    by_label = row_label_tokens(table_text)
    if not by_label:
        return 0

    bound = 0
    for measurement in measurements:
        evidence_ids = [
            item
            for item in (measurement.get("evidence_ids") or [])
            if isinstance(item, str)
        ]
        if table_evidence_id not in evidence_ids:
            continue
        provenance = measurement.get("provenance")
        provenance = provenance if isinstance(provenance, Mapping) else {}
        raw_label = str(
            provenance.get("reference_raw") or provenance.get("reference_key") or ""
        ).strip()
        if not raw_label:
            continue
        key = normalize_reference_label(raw_label).key
        token = by_label.get(key)
        if token is None:
            continue
        mol_id = mapping.get(token)
        if not mol_id:
            continue
        measurement["mol_id"] = mol_id
        bound += 1
    return bound


__all__ = [
    "bind_table_rows",
    "row_label_tokens",
    "table_row_tokens",
    "token_molecules",
]
