"""Normalize and deduplicate extracted molecule candidates.

Validates SMILES through RDKit, canonicalizes valid structures, and merges
duplicate detections into ``Molecule`` records consumed by the
persistence and Markush review stages.

``Molecule`` is the shared molecule entity between the pipeline and core;
``DetectionSource`` and ``ExtractionResult`` remain raw observation records.
"""

from __future__ import annotations

from typing import Any

from rdkit import Chem

from mbforge.domain.molecule import Molecule
from mbforge.domain.types import (
    DetectionSource,
    ExtractionResult,
)
from mbforge.foundation.logger import get_logger

logger = get_logger("mbforge.service.pipeline.detection.normalization")

# Default set of allowed chemical elements for normalized molecules.
#
# This whitelist intentionally excludes most metals and heavy/main-group elements
# because the current pipeline (MolParser + library) is tuned for small
# organic / drug-like molecules. Organometallic or inorganic structures that
# contain Re, Rf, Pb, Hg, etc. are rejected rather than silently imported with
# likely misread R-group labels. Callers can override this behavior by passing
# a custom ``allowed_elements`` set to :func:`normalize_molecules`.
DEFAULT_ALLOWED_ELEMENTS = {
    "C",
    "N",
    "O",
    "S",
    "F",
    "Cl",
    "Br",
    "I",
    "P",
    "B",
    "Si",
    "Se",
    "As",
    "H",
    "*",
}


def _detection_from_result(r: ExtractionResult) -> DetectionSource:
    """Build a DetectionSource from an ExtractionResult."""
    return DetectionSource(
        source="image",
        page=r.page_idx,
        bbox=r.bbox_pdf,
        image_path=(r.mol_img_path.replace("\\", "/") if r.mol_img_path else None),
        confidence=r.moldet_conf,
        conf_moldet=r.moldet_conf,
    )


def _structure_fields(result: ExtractionResult) -> tuple[str, bool, str, str]:
    """Return Layer 1 plus the optional Markush payload.

    MolParser image results provide Layer 1 explicitly in ``smiles``.
    """
    raw = result.smiles.strip()
    metadata = result.properties
    markush = isinstance(metadata, dict) and metadata.get("markush") is True
    esmiles = result.esmiles.strip() if markush else ""
    groups = (
        metadata.get("groups", "") if markush and isinstance(metadata, dict) else ""
    )
    if not isinstance(groups, str):
        groups = ""
    return raw, markush, esmiles, groups


def _identity_key(
    canonical_smiles: str,
    *,
    markush: bool,
    esmiles: str,
    groups: str,
) -> tuple[str, ...]:
    if markush:
        return ("markush", canonical_smiles, esmiles, groups)
    return ("normal", canonical_smiles)


def _name_source(result: ExtractionResult) -> str:
    """Return where a designation came from: the page's own text or a crop.

    A designation the *page's text* prints beside a drawing is the document's
    own statement about that drawing; a designation read off the crop window is
    a guess about the neighbourhood. The difference decides which evidence
    outweighs which.
    """
    metadata = result.properties if isinstance(result.properties, dict) else {}
    # ``repeated_print`` is the page's own text too: the number was read off
    # the page on two drawings of the same compound, not guessed from a crop.
    source = metadata.get("label_source")
    return "page_text" if source in {"page_text", "repeated_print"} else "crop"


def _append_name_metadata(properties: dict[str, Any], result: ExtractionResult) -> None:
    names: list[str] = properties.setdefault("detection_names", [])
    if result.name not in names:
        names.append(result.name)
    # The designation each *drawing* carries. A patent prints a compound
    # more than once, and one of those printings may be recognized
    # differently, so the association has to count the printings that agree
    # rather than read one merged label set.
    claims: list[dict[str, Any]] = properties.setdefault("detection_designations", [])
    claims.append(
        {
            "name": result.name,
            "page": result.page_idx,
            "confidence": result.moldet_conf,
            "source": _name_source(result),
        }
    )
    # Track each distinct name with the highest detection confidence it
    # was seen at, so :func:`select_molecule_name` can rank candidates
    # deterministically instead of letting input order decide.
    candidates: list[dict[str, Any]] = properties.setdefault("name_candidates", [])
    for candidate in candidates:
        if candidate["name"] == result.name:
            candidate["confidence"] = max(candidate["confidence"], result.moldet_conf)
            # A name the page's own text printed outranks the same name
            # read off a crop window.
            if candidate.get("source") != "page_text":
                candidate["source"] = _name_source(result)
            break
    else:
        candidates.append(
            {
                "name": result.name,
                "confidence": result.moldet_conf,
                "source": _name_source(result),
            }
        )


def _append_labels(properties: dict[str, Any], metadata: dict[str, Any]) -> None:
    # Imported lazily to avoid a circular import at module load time
    # (label_normalization is otherwise dependency-free).
    from mbforge.service.pipeline.detection.label_normalization import (
        LabelKind,
        normalize_label,
    )

    for key in ("formula_label", "label"):
        value = metadata.get(key)
        if not isinstance(value, str):
            continue
        # Preserve the original OCR string in role_contexts so the
        # classifier can still inspect it; the canonical triple goes on
        # top-level properties for persistence.
        contexts: list[str] = properties.setdefault("role_contexts", [])
        if value and value not in contexts:
            contexts.append(value)
        # Back-compat: write the original string under its old key so
        # any reader still keyed on ``formula_label`` / ``label`` keeps
        # working.
        properties[key] = value
        normalized = normalize_label(value)
        if normalized is None:
            # Unknown labels are still recorded for traceability; they
            # just don't contribute a normalized form.
            properties.setdefault("raw_label", value)
            properties.setdefault("label_kind", LabelKind.UNKNOWN.value)
            continue
        # Only overwrite if we have not yet seen a value; later
        # detections of the same molecule must not erase an earlier
        # label — the first non-empty OCR hit is the canonical one.
        if "raw_label" not in properties:
            properties["raw_label"] = normalized.raw
            properties["normalized_label"] = normalized.normalized
            properties["label_kind"] = normalized.kind.value


def _append_context_strings(
    properties: dict[str, Any], metadata: dict[str, Any]
) -> None:
    for key in ("role_context", "page_context", "caption"):
        value = metadata.get(key)
        if isinstance(value, str):
            contexts = properties.setdefault("role_contexts", [])
            if value and value not in contexts:
                contexts.append(value)


def _append_ocr_labels(properties: dict[str, Any], metadata: dict[str, Any]) -> None:
    # Crop-label OCR reads (compound numbers / group formulas from the
    # DBSCAN "others" image): keep them for review and Markush hints.
    labels = metadata.get("ocr_labels")
    if isinstance(labels, list):
        merged_labels: list[str] = properties.setdefault("ocr_labels", [])
        for label in labels:
            if isinstance(label, str) and label and label not in merged_labels:
                merged_labels.append(label)
    # Recommended single identifier: first non-empty suggestion wins
    # (detections merge in order; later suggestions are redundant).
    primary = metadata.get("ocr_labels_primary")
    if isinstance(primary, str) and primary:
        properties.setdefault("ocr_labels_primary", primary)


def _append_detection_metadata(
    properties: dict[str, Any], result: ExtractionResult
) -> None:
    """Preserve labels that may disambiguate Markush from concrete structures.

    The canonical SMILES is not enough for this decision: a generic drawing
    can be misread as a valid closed SMILES.  Keep the small textual signals
    supplied by OCR/label extraction when equivalent SMILES are merged.

    For ``formula_label`` and ``label`` keys we additionally run the raw
    value through :func:`label_normalization.normalize_label` and store
    the canonical ``raw_label`` / ``normalized_label`` / ``label_kind``
    triple directly on ``properties``. Downstream persistence reads these
    fields; the legacy ``formula_label`` / ``label`` keys are still written
    for back-compat with readers that are keyed on them.
    """
    if result.name:
        _append_name_metadata(properties, result)
    metadata = result.properties
    if not isinstance(metadata, dict):
        return
    if metadata.get("markush") is True:
        properties["markush"] = True
        groups = metadata.get("groups")
        if isinstance(groups, str):
            properties["groups"] = groups
    # Merged drawings of one structure: the weakest recognition governs how
    # much the molecule needs review, so keep the minimum confidence.
    conf = metadata.get("rec_conf")
    if isinstance(conf, (int, float)):
        previous = properties.get("rec_conf")
        properties["rec_conf"] = (
            float(conf) if previous is None else min(float(previous), float(conf))
        )
    _append_labels(properties, metadata)
    _append_context_strings(properties, metadata)
    _append_ocr_labels(properties, metadata)


def select_molecule_name(
    candidates: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Deterministically pick the best name from merged candidates.

    Candidates are ``{"name": str, "confidence": float, "source": str}`` dicts
    in the order they were first detected. Ranking rules, highest priority
    first:

    1. A compound/example label the **page's own text** printed beside the
       drawing — the document's own statement about it.
    2. Any other compound/example label.
    3. Non-empty names that pass label normalization (any other kind).
    4. Any other non-empty name.

    Within a tier the higher detection confidence wins; remaining ties are
    broken by the original candidate order, so the result never depends on
    dictionary or input ordering beyond first-detection order.

    Returns a selection record ``{"name", "rule", "confidence"}`` suitable
    for storing on ``Molecule.properties``, or ``None`` when there
    are no candidates.
    """
    if not candidates:
        return None
    # Imported lazily to avoid a circular import at module load time
    # (label_normalization is otherwise dependency-free).
    from mbforge.service.pipeline.detection.label_normalization import (
        LabelKind,
        normalize_label,
    )

    def _rank(indexed: tuple[int, dict[str, Any]]) -> tuple[int, float, int]:
        index, candidate = indexed
        normalized = normalize_label(candidate["name"])
        if normalized is not None and normalized.kind in (
            LabelKind.COMPOUND,
            LabelKind.EXAMPLE,
        ):
            # A designation the page itself printed outranks the same
            # designation read off a crop window, whatever its confidence: the
            # first is the document's statement, the second a guess about the
            # neighbourhood.
            tier = 0 if candidate.get("source") == "page_text" else 1
        elif normalized is not None:
            tier = 2
        else:
            tier = 3
        return (tier, -float(candidate.get("confidence", 0.0)), index)

    best = min(enumerate(candidates), key=_rank)
    tier = _rank(best)[0]
    rule = (
        "page_text_compound_label",
        "normalized_compound_label",
        "normalized_label",
        "non_empty_name",
    )[tier]
    candidate = best[1]
    return {
        "name": candidate["name"],
        "rule": rule,
        "confidence": candidate.get("confidence", 0.0),
    }


def _canonical_smiles(result: ExtractionResult) -> str:
    try:
        molecule = Chem.MolFromSmiles(result.smiles)
    except Exception:  # noqa: BLE001 - one bad SMILES must not stop the page
        return ""
    if molecule is None:
        return ""
    try:
        return Chem.MolToSmiles(molecule, canonical=True, isomericSmiles=True)
    except Exception:  # noqa: BLE001 - canonicalization must not stop the page
        return ""


def _unassigned_compound_groups(
    results: list[ExtractionResult],
) -> dict[tuple[int, str], list[ExtractionResult]]:
    from mbforge.service.pipeline.detection.label_normalization import (
        LabelKind,
        normalize_label,
    )

    groups: dict[tuple[int, str], list[ExtractionResult]] = {}
    for result in results:
        if str(result.name or "").strip():
            continue
        properties = result.properties if isinstance(result.properties, dict) else {}
        labels = properties.get("ocr_labels_unassigned")
        if not isinstance(labels, list) or not labels:
            continue
        for text in labels:
            if not isinstance(text, str) or not text.strip():
                continue
            normalized = normalize_label(text)
            if normalized is None or normalized.kind is not LabelKind.COMPOUND:
                continue
            page = -1 if result.page_idx is None else int(result.page_idx)
            groups.setdefault((page, normalized.normalized), []).append(result)
            break
    return groups


def _agreed_structure(drawings: list[ExtractionResult]) -> str | None:
    canonical = {_canonical_smiles(drawing) for drawing in drawings}
    canonical.discard("")
    if len(canonical) != 1:
        # The drawings disagree about the structure: still ambiguous.
        return None
    (only,) = canonical
    if "*" in only:
        # A Markush scaffold names a scheme, not a finished compound.
        return None
    return only


def _assign_repeated_label(drawing: ExtractionResult, label: str) -> None:
    drawing.name = label
    properties = drawing.properties
    properties.pop("ocr_labels_unassigned", None)
    properties.pop("ocr_labels_unassigned_primary", None)
    assigned = properties.setdefault("ocr_labels", [])
    if isinstance(assigned, list) and label not in assigned:
        assigned.append(label)
    properties["ocr_labels_primary"] = label
    properties["label_source"] = "repeated_print"


def resolve_repeated_print_labels(results: list[ExtractionResult]) -> int:
    """Give a printed number back to the drawings that all show one compound.

    A patent prints the same compound more than once on a page — the product in
    a scheme and the product again as the figure it belongs to. The geometry
    then cannot settle which drawing owns the number, so the number is left
    unassigned: the structure keeps no name, no rule can bind it to its
    compound, and every reading that cites it stays unowned.

    When every drawing that read the same number resolves to the same
    structure, the number is that compound's, and it is assigned to them. Two
    drawings that disagree about the structure stay unassigned: that is a
    genuine ambiguity a reader must settle.
    """
    resolved = 0
    for (_page, label), drawings in _unassigned_compound_groups(results).items():
        if len(drawings) < 2:
            continue
        if _agreed_structure(drawings) is None:
            continue
        for drawing in drawings:
            _assign_repeated_label(drawing, label)
            resolved += 1
    return resolved


def _merge_detection(existing: Molecule, r: ExtractionResult) -> None:
    """Append a detection to an existing molecule and keep it sorted."""
    existing.detections.append(_detection_from_result(r))
    existing.detections.sort(key=lambda d: d.confidence, reverse=True)
    _append_detection_metadata(existing.properties, r)


def normalize_molecules(
    results: list[ExtractionResult],
    *,
    allowed_elements: set[str] | None = None,
) -> list[Molecule]:
    """Validate SMILES, canonicalize, and deduplicate candidates.

    Valid molecules are keyed by Layer-1 canonical SMILES for normal molecules,
    and by Layer-1 plus the original Markush E-SMILES/groups for Markush
    molecules. Invalid records use the same identity shape with their raw
    Layer-1 value.

    Args:
        results: Extraction results from MolParser / text extraction.
        allowed_elements: Optional override for the element whitelist. When
            ``None``, :data:`DEFAULT_ALLOWED_ELEMENTS` is used. Pass a broader
            set (e.g. including ``"Fe"``, ``"Pt"``) to accept organometallic
            or inorganic structures.
    """
    by_canonical: dict[tuple[str, ...], Molecule] = {}
    by_invalid: dict[tuple[str, ...], Molecule] = {}

    def _reject(
        result: ExtractionResult, identity_key: tuple[str, ...], reason: str
    ) -> None:
        """Record *result* as rejected, merging with an existing identity."""
        raw_value, markush_value, original_esmiles, _groups = _structure_fields(result)
        stored_esmiles = original_esmiles if markush_value else raw_value
        existing = by_invalid.get(identity_key)
        if existing is not None:
            _merge_detection(existing, result)
            return
        properties: dict[str, Any] = {}
        _append_detection_metadata(properties, result)
        by_invalid[identity_key] = Molecule(
            canonical_smiles=raw_value,
            esmiles=stored_esmiles,
            name=result.name,
            sources=["image"],
            detections=[_detection_from_result(result)],
            status="rejected",
            reject_reason=reason,
            properties=properties,
        )

    # Pre-filter only for clearly unusable fragments. We do NOT reject SMILES
    # containing ``*`` here — ``*`` is a valid Markush wildcard atom (used by
    # patent R-group definitions) and is exactly what MolParser emits for
    # markush structures. RDKit can parse and round-trip Markush SMILES, so
    # let it be the authoritative gate.
    def _is_unusable_fragment(smiles: str) -> bool:
        if not smiles or len(smiles) < 3:
            return True
        # pure numeric (no atoms at all) — clearly garbage
        return bool(smiles.isdigit())

    for r in results:
        raw, markush, original_esmiles, groups = _structure_fields(r)
        stored_esmiles = original_esmiles if markush else raw
        identity = _identity_key(
            raw,
            markush=markush,
            esmiles=original_esmiles,
            groups=groups,
        )
        if _is_unusable_fragment(raw):
            logger.debug("Rejected low-quality SMILES: %s", raw)
            _reject(r, identity, "low_quality_smiles")
            continue

        try:
            mol = Chem.MolFromSmiles(raw)
        except Exception as exc:  # noqa: BLE001 - RDKit parse guard
            logger.debug("RDKit error for %r: %s", raw, exc)
            mol = None

        if mol is None:
            logger.debug("Rejected invalid SMILES: %s", raw)
            _reject(r, identity, "invalid_smiles")
            continue

        # Element whitelist — RDKit accepts some rare elements that have
        # no place in a drug-like molecule library (e.g. ``[Re]`` for Rhenium,
        # ``[Rf]`` for Rutherfordium). These are almost always MolParser
        # mis-reading R-group subscripts (Rₑ / R_f). Treat as garbage.
        # The whitelist is configurable via ``allowed_elements`` so callers
        # can opt-in to organometallic/inorganic structures.
        allowed = (
            allowed_elements
            if allowed_elements is not None
            else DEFAULT_ALLOWED_ELEMENTS
        )
        invalid_atoms = [
            a.GetSymbol() for a in mol.GetAtoms() if a.GetSymbol() not in allowed
        ]
        if invalid_atoms:
            logger.debug(
                "Rejected SMILES with non-chemistry elements %s: %s",
                invalid_atoms,
                raw,
            )
            _reject(r, identity, "invalid_element")
            continue

        try:
            canonical = Chem.MolToSmiles(mol, canonical=True, isomericSmiles=True)
        except Exception as exc:  # noqa: BLE001 - canonicalization failure rejects the candidate
            logger.debug("RDKit canonicalization error for %r: %s", raw, exc)
            _reject(r, identity, "canonicalization_failed")
            continue

        identity = _identity_key(
            canonical,
            markush=markush,
            esmiles=original_esmiles,
            groups=groups,
        )
        if identity in by_canonical:
            _merge_detection(by_canonical[identity], r)
        else:
            properties = {}
            _append_detection_metadata(properties, r)
            by_canonical[identity] = Molecule(
                canonical_smiles=canonical,
                esmiles=stored_esmiles,
                name=r.name,
                sources=["image"],
                detections=[_detection_from_result(r)],
                status="pending",
                properties=properties,
            )

    normalized = list(by_canonical.values()) + list(by_invalid.values())
    for molecule in normalized:
        # Re-select the merged name deterministically: the first detection's
        # name must not permanently override a better label seen later.
        selection = select_molecule_name(molecule.properties.get("name_candidates", []))
        if selection is not None:
            molecule.name = selection["name"]
            molecule.properties["name_selection"] = selection
    return normalized
