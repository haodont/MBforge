"""Small RDKit helpers shared by the detection and patent layers.

Keeping them here removes the last reason for the patent rules to import a
detection module just to weigh a molecule.
"""

from __future__ import annotations

from typing import Any


def largest_fragment_mol(smiles: str) -> Any | None:
    """The heaviest fragment of a SMILES — the salt-stripped parent structure."""
    from rdkit import Chem

    try:
        mol = Chem.MolFromSmiles(smiles)
    except Exception:  # noqa: BLE001 — RDKit raises bare exceptions
        return None
    if mol is None:
        return None
    frags = Chem.GetMolFrags(mol, asMols=True)
    if not frags:
        return None
    return max(frags, key=lambda frag: frag.GetNumHeavyAtoms())


def exact_mass(smiles: str) -> float | None:
    """Monoisotopic mass of the largest fragment (salt-stripped)."""
    from rdkit.Chem import rdMolDescriptors

    main = largest_fragment_mol(smiles)
    if main is None:
        return None
    try:
        return float(rdMolDescriptors.CalcExactMolWt(main))
    except Exception:  # noqa: BLE001
        return None
