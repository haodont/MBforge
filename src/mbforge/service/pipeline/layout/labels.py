"""Hiro-Layout label vocabulary: detector label → RegionType → evidence category.

Two mapping tiers, taken from the ChemLayout source project:

    detector label (25)  →  RegionType (product vocabulary)  →  category (closed set)

The middle tier decouples the model's label table from the product vocabulary,
so swapping detectors only rewrites ``HIRO_LABEL_TO_REGION_TYPE`` while every
downstream consumer keeps reading ``RegionType`` / category.

``category`` is MBForge's evidence category, imported from
:mod:`mbforge.domain.evidence_kind` (``text`` / ``table`` / ``image`` /
``molecule``); :func:`kind_vocab` is what the evidence layer registers.
"""

from __future__ import annotations

from mbforge.domain.evidence_kind import IMAGE, MOLECULE, TABLE, TEXT

#: Hiro-Layout label → RegionType.
#:
#: Choices worth keeping (they are why ``chem`` is ``image`` and not something
#: new):
#:   - ``chem`` (化学式) is a structure-diagram region — the input for molecule
#:     recognition — matching how PP-DocLayoutV3 classes structures as ``image``.
#:   - ``eqn`` → ``formula`` (its own RegionType), ``rxn`` → ``reaction``.
#:   - ``noise`` keeps its own RegionType; its category is still ``image``.
HIRO_LABEL_TO_REGION_TYPE: dict[str, str] = {
    "title": "title",
    "sec": "text",
    "text": "text",
    "photo": "image",
    "seq": "table",
    "tab": "table",
    "head": "header",
    "foot": "footer",
    "draw": "image",
    "mnote": "text",
    "cap": "text",
    "struc": "image",
    "figno": "text",
    "lineno": "text",
    "colno": "text",
    "ref": "text",
    "toc": "text",
    "noise": "noise",
    "eqn": "formula",
    "chem": "image",
    "figcx": "image",
    "rxn": "reaction",
    "bib": "text",
    "srep": "text",
    "graph": "chart",
}

#: RegionType → MBForge evidence category.
REGION_TYPE_CATEGORY: dict[str, str] = {
    "text": TEXT,
    "title": TEXT,
    "formula": TEXT,
    "header": TEXT,
    "footer": TEXT,
    "page_number": TEXT,
    "table": TABLE,
    "image": IMAGE,
    "chart": IMAGE,
    "reaction": IMAGE,
    "seal": IMAGE,
    "noise": IMAGE,
    "molecule": MOLECULE,
}

#: RegionTypes that OCR should read as running text.
TEXT_REGION_TYPES: frozenset[str] = frozenset({"text", "title", "formula"})


def region_type_of(label: str) -> str:
    """RegionType of a detector label (unknown labels fall back to ``text``)."""
    return HIRO_LABEL_TO_REGION_TYPE.get(label, "text")


def is_read_as_text(label: str) -> bool:
    """Whether the layout producer OCRs this detector label as running text.

    Unknown labels — ``molecule`` included — are not detector text labels and
    answer ``False``.
    """
    return HIRO_LABEL_TO_REGION_TYPE.get(label) in TEXT_REGION_TYPES


def is_masked_region(label: str) -> bool:
    """Whether this detector label is OCR'd with its structure drawings masked.

    The region set the ``[MOL:n]`` contract numbers over: running text and
    tables both blank a drawing before recognition, so both own tokens, and a
    reader resolving them must select exactly this set or the page's drawings
    would be numbered differently and the wrong one named.
    """
    region_type = HIRO_LABEL_TO_REGION_TYPE.get(label)
    return region_type in TEXT_REGION_TYPES or region_type == "table"


def category_of_region_type(region_type: str) -> str:
    """Evidence category of a RegionType (unknown types fall back to ``image``)."""
    return REGION_TYPE_CATEGORY.get(region_type, IMAGE)


def category_of_label(label: str) -> str:
    """Evidence category of a detector label."""
    return category_of_region_type(region_type_of(label))


def kind_vocab() -> dict[str, str]:
    """``{label: category}`` for every label the layout producer emits.

    Every label the layout producer can emit is declared here: the detector's
    own labels plus ``molecule`` (MolDet-derived regions, including R3 yields and
    R4 container children). The evidence layer registers this vocabulary, so
    ``category_of(kind)`` succeeds downstream — an undeclared label would raise
    ``UnknownKind``.
    """
    vocab = {
        label: category_of_region_type(region_type)
        for label, region_type in HIRO_LABEL_TO_REGION_TYPE.items()
    }
    vocab["molecule"] = MOLECULE
    return vocab


__all__ = [
    "HIRO_LABEL_TO_REGION_TYPE",
    "IMAGE",
    "MOLECULE",
    "REGION_TYPE_CATEGORY",
    "TABLE",
    "TEXT",
    "TEXT_REGION_TYPES",
    "category_of_label",
    "category_of_region_type",
    "kind_vocab",
    "region_type_of",
]
