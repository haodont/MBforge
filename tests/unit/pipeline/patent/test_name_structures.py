"""A printed name binds the reading only when it resolves to a stored structure.

Covers the locant-template grammar (`name_structures._PARENTS` + the substitutive
parser): a substituted name must assemble to the structure the library stores,
including fragments no dictionary ever listed, a locant printed twice, and a
compound whose amine substituent is itself a substituted ring.

Exercises ``bind_name_matches`` (through
``mbforge.service.pipeline.patent.name_structures``): the activity table cites
``Example 11`` while the section prints compound 11's systematic name, so the
name is the only handle joining them. The join is trusted only when the parsed
structure is one the document already stores — a name that parses to some other
compound must leave the reading untouched.

Covers: the name→structure route for WO/US filings (US20250289792A1 cites 104
readings by example number), and the gate that keeps a vocabulary mistake from
writing a wrong link.
"""

from __future__ import annotations

from mbforge.domain.molecule import Molecule
from mbforge.service.pipeline.patent.name_structures import (
    bind_name_matches,
    chinese_structure,
    english_structure,
    structure_from_name,
)

#: Example 11 of US20250289792A1, as the library stores it.
STORED_11 = "O=S1(=O)N=C(NCCF)Nc2c(-c3cccc(F)c3Cl)cc(F)cc21"
NAME_11 = (
    "5-(2-chloro-3-fluorophenyl)-7-fluoro-3-((2-fluoroethyl)amino)-"
    "4H-benzo[e][1,2,4]thiadi-azine 1,1-dioxide"
)


def _candidate(smiles: str) -> Molecule:
    return Molecule(
        mol_id=smiles, canonical_smiles=smiles, smiles=smiles, properties={}
    )


def _measurement(key: str) -> dict:
    return {
        "measurement_id": f"m-{key}",
        "provenance": {"reference_raw": f"Example {key}", "reference_key": key},
    }


def test_english_name_parses_to_the_stored_structure():
    assert english_structure(NAME_11) == STORED_11


def test_hyphenated_ocr_name_still_parses():
    """``thiadi-azine`` and ``methyl-amino`` are line breaks, not bonds."""
    hyphenated = (
        "5-(2-chloro-3-fluorophenyl)-7-fluoro-3-(methyl-amino)-"
        "4H-benzo[e][1,2,4]thiadi-azine 1,1-dioxide"
    )

    parsed = english_structure(hyphenated)

    assert parsed is not None
    assert parsed == english_structure(hyphenated.replace("-azine", "azine"))


def test_chinese_name_parses_to_a_structure():
    name = "(1S,3R)-N1-(6-氯-2-(三氟甲基)喹啉-4-基)-N3-(3-氯吡啶-2-基)环己烷-1,3-二胺"

    parsed = chinese_structure(name)

    assert parsed is not None
    # Same connectivity the document stores, stereo descriptors aside.
    assert parsed.replace("@@", "").replace("@", "") == structure_from_name(
        name
    ).replace("@@", "").replace("@", "")


def test_reading_binds_when_the_name_matches_a_stored_structure():
    measurement = _measurement("11")
    names = [{"label_key": "@example:11", "name_clean": NAME_11}]

    bound = bind_name_matches([measurement], names, [_candidate(STORED_11)])

    assert bound == 1
    assert measurement["mol_id"] == STORED_11


def test_reading_is_left_alone_when_the_parsed_structure_is_not_stored():
    """The vocabulary parses, but the document stores a different compound."""
    measurement = _measurement("11")
    names = [{"label_key": "@example:11", "name_clean": NAME_11}]

    bound = bind_name_matches(
        [measurement], names, [_candidate("CCOC(=O)C(CC)C(=O)C(C)CC")]
    )

    assert bound == 0
    assert "mol_id" not in measurement


def test_unsupported_name_binds_nothing():
    measurement = _measurement("55")
    names = [
        {
            "label_key": "@example:55",
            "name_clean": (
                "2-(((5-(3-chloro-2-fluoropyridin-4-yl)-1,1-dioxido-4H-benzo[e]"
                "[1,2,4]thiadiazin-3-yl) amino)methyl)thiazole-5-carbonitrile"
            ),
        }
    ]

    bound = bind_name_matches([measurement], names, [_candidate(STORED_11)])

    assert bound == 0
    assert "mol_id" not in measurement


def test_unlisted_substituent_assembles_from_the_locant_grammar():
    """``2-chloro-5-fluorophenyl`` never had a dictionary entry; the grammar builds it."""
    assert (
        structure_from_name(
            "5-(2-chloro-5-fluorophenyl)-3-(methylamino)-"
            "4H-benzo[e][1,2,4]thiadiazine 1,1-dioxide"
        )
        == "CNC1=NS(=O)(=O)c2cccc(-c3cc(F)ccc3Cl)c2N1"
    )


def test_repeated_locant_takes_the_group_twice():
    """``2,2-difluoroethyl`` prints one locant twice on the same carbon."""
    # -CH2-CHF2: the free valence stays on C1, both fluorines land on C2.
    assert english_structure("2,2-difluoroethyl") == "CC(F)F"


def test_amine_whose_ring_is_substituted_still_binds():
    """The 3-position amine may be an aryl carrying its own substituent."""
    assert (
        structure_from_name(
            "3-((4-isopropylphenyl)amino)-5-cyclopropyl-"
            "4H-benzo[e][1,2,4]thiadiazine 1,1-dioxide"
        )
        == "CC(C)c1ccc(NC2=NS(=O)(=O)c3cccc(C4CC4)c3N2)cc1"
    )


def test_substituent_that_donates_an_nh_hydrogen_keeps_its_hydrogen():
    """A pyrazole locant borrows ``[nH]``'s hydrogen and gets it back.

    ``_add_dummy`` moves an aromatic nitrogen's hydrogen onto the dummy so the
    new bond has a valence, and ``_finish`` must restore it when the locant ends
    up unsubstituted. Restoring it needs the *post-deletion* index: the atom
    recorded before the dummies are removed either runs off the end (RDKit
    ``Range Error``, measured on three US20250289792A1 names, where the run died
    with ``33 < 28``) or silently names a different atom.
    """
    # The methylpyrazolyl locant stays substituted, so its hydrogen must come back
    # onto the ring nitrogen, not onto some unrelated atom.
    assert (
        structure_from_name(
            "3-((4-isopropylphenyl)amino)-5-(5-methyl-1H-pyrazol-3-yl)-"
            "4H-benzo[e][1,2,4]thiadiazine 1,1-dioxide"
        )
        == "Cc1cc(-c2cccc3c2NC(Nc2ccc(C(C)C)cc2)=NS3(=O)=O)n[nH]1"
    )
    assert (
        structure_from_name(
            "3-((4-isopropylphenyl)amino)-5-(3-methyl-1H-pyrazol-4-yl)-"
            "4H-benzo[e][1,2,4]thiadiazine 1,1-dioxide"
        )
        == "Cc1n[nH]cc1-c1cccc2c1NC(Nc1ccc(C(C)C)cc1)=NS2(=O)=O"
    )


def test_unparsable_name_returns_none_instead_of_raising():
    """No printed name may abort a document's Patent stage.

    A grammar candidate can assemble to a valence the sanitizer refuses; the
    answer is "this name is not supported", never an exception that takes the
    whole run down.
    """
    assert (
        structure_from_name(
            "3-((4-isopropylphenyl)amino)-5-(1H-pyrazol-1-yl)-"
            "4H-benzo[e][1,2,4]thiadiazine 1,1-dioxide"
        )
        is None
    )
