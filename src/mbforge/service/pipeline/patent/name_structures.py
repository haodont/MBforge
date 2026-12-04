"""Printed chemistry name → the structure the document already stores.

A WO/US filing heads its examples with the compound's systematic name and cites
that example by number in the activity table, while the drawing sits in the
section. Nothing in the two printings agrees textually, so no label rule can join
them. This module closes that gap by *reading the name*.

A substitutive name is ``<locant>-<substituent>`` prefixes in front of one parent,
nested by brackets. The engine keeps one locant-mapped template per parent
hydride (a plain molecule carrying a ``*:<locant>`` dummy on every substitutable
atom) and one per terminal group, then bonds each parsed prefix at its printed
locant. A new compound therefore needs no new entry: only a stem or a terminal
group the grammar does not know yet fails, and that failure is reported.

Three gates, all required, and a failure at any of them yields nothing:

* the assembled SMILES must sanitise in RDKit;
* its canonical form must equal a stored molecule's canonical SMILES (an exact
  match, not a mass or a similarity — a name that parses to some other compound
  contributes nothing);
* a Markush scaffold is never produced, and no molecule is created here.

A parser mistake therefore cannot corrupt data: it can only fail to bind.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from rdkit import Chem, RDLogger

from mbforge.foundation.logger import get_logger

RDLogger.DisableLog("rdApp.*")
logger = get_logger(__name__)


# ── locant templates ──────────────────────────────────────────────────────
#: Parent hydride -> (plain SMILES, {printed locant: atom index}, attach locant).
#: A ring writes its locants on the ring; a protonated aromatic nitrogen keeps
#: its hydrogen until a substituent claims it.
_PARENTS: dict[str, tuple[str, dict[int, int], int]] = {
    "benzene": ("c1ccccc1", {i + 1: i for i in range(6)}, 1),
    "pyridine": ("n1ccccc1", {i + 1: i for i in range(6)}, 2),
    "pyrimidine": ("n1cnccc1", {i + 1: i for i in range(6)}, 2),
    "pyrazine": ("n1ccncc1", {i + 1: i for i in range(6)}, 2),
    "pyridazine": ("n1ncccc1", {i + 1: i for i in range(6)}, 3),
    "pyrazole": ("[nH]1nccc1", {i + 1: i for i in range(5)}, 4),
    "imidazole": ("[nH]1cncc1", {i + 1: i for i in range(5)}, 2),
    "triazole": ("[nH]1ncnc1", {i + 1: i for i in range(5)}, 3),
    "tetrazole": ("[nH]1nnnc1", {i + 1: i for i in range(5)}, 5),
    "thiazole": ("s1cncc1", {i + 1: i for i in range(5)}, 2),
    "isothiazole": ("s1nccc1", {i + 1: i for i in range(5)}, 3),
    "oxazole": ("o1cncc1", {i + 1: i for i in range(5)}, 2),
    "isoxazole": ("o1nccc1", {i + 1: i for i in range(5)}, 3),
    "thiadiazole": ("s1ncnc1", {i + 1: i for i in range(5)}, 3),
    "oxadiazole": ("o1ncnc1", {i + 1: i for i in range(5)}, 3),
    "thiophene": ("s1cccc1", {i + 1: i for i in range(5)}, 2),
    "furan": ("o1cccc1", {i + 1: i for i in range(5)}, 2),
    # fused bicycles: the fusion atoms carry no locant, so 1..4 run over the
    # heteroring and 5..8 over the benzenoid ring without skipping an index
    "quinoline": (
        "n1cccc2ccccc21",
        {1: 0, 2: 1, 3: 2, 4: 3, 5: 5, 6: 6, 7: 7, 8: 8},
        4,
    ),
    "indole": (
        "[nH]1ccc2ccccc21",
        {1: 0, 2: 1, 3: 2, 4: 4, 5: 5, 6: 6, 7: 7},
        3,
    ),
    "benzimidazole": (
        "[nH]1cnc2ccccc21",
        {1: 0, 2: 1, 3: 2, 4: 4, 5: 5, 6: 6, 7: 7},
        2,
    ),
    "cycloheptane": ("C1CCCCCC1", {i + 1: i for i in range(7)}, 1),
    "cyclooctane": ("C1CCCCCCC1", {i + 1: i for i in range(8)}, 1),
    "cyclohexane": ("C1CCCCC1", {i + 1: i for i in range(6)}, 1),
    "cyclopentane": ("C1CCCC1", {i + 1: i for i in range(5)}, 1),
    "cyclobutane": ("C1CCC1", {i + 1: i for i in range(4)}, 1),
    "cyclopropane": ("C1CC1", {i + 1: i for i in range(3)}, 1),
    "tetrahydrofuran": ("O1CCCC1", {i + 1: i for i in range(5)}, 2),
    "tetrahydropyran": ("O1CCCCC1", {i + 1: i for i in range(6)}, 2),
    "oxetane": ("O1CCC1", {i + 1: i for i in range(4)}, 3),
    "azetidine": ("N1CCC1", {i + 1: i for i in range(4)}, 3),
    "pyrrolidine": ("N1CCCC1", {i + 1: i for i in range(5)}, 3),
    "piperidine": ("N1CCCCC1", {i + 1: i for i in range(6)}, 4),
    "piperazine": ("N1CCNCC1", {i + 1: i for i in range(6)}, 2),
    "morpholine": ("O1CCNCC1", {i + 1: i for i in range(6)}, 2),
    "methane": ("C", {1: 0}, 1),
    "ethane": ("CC", {1: 0, 2: 1}, 1),
    "propane": ("CCC", {1: 0, 2: 1, 3: 2}, 1),
    "butane": ("CCCC", {1: 0, 2: 1, 3: 2, 4: 3}, 1),
    "pentane": ("CCCCC", {1: 0, 2: 1, 3: 2, 4: 3, 5: 4}, 1),
    "hexane": ("CCCCCC", {1: 0, 2: 1, 3: 2, 4: 3, 5: 4, 6: 5}, 1),
    # linker parents: locants 1..6 are the ring, 7 is the chain atom
    "benzyl": ("Cc1ccccc1", {**{i + 1: i + 1 for i in range(6)}, 7: 0}, 7),
    "phenethyl": ("CCc1ccccc1", {**{i + 1: i + 1 for i in range(6)}, 7: 0, 8: 1}, 7),
    # the fused bicycle US20250289792A1 prints for every example
    "benzothiadiazine": ("O=S1(=O)N=CNc2ccccc21", {3: 4, 5: 7, 6: 8, 7: 9, 8: 10}, 3),
    "benzonitrile": ("N#Cc1ccccc1", {i + 1: i + 2 for i in range(6)}, 1),
}

#: Printed stem -> parent hydride.
_STEMS: dict[str, str] = {
    "phenyl": "benzene",
    "benzyl": "benzyl",
    "phenethyl": "phenethyl",
    "cyclohexyl": "cyclohexane",
    "cycloheptyl": "cycloheptane",
    "cyclooctyl": "cyclooctane",
    "cyclopentyl": "cyclopentane",
    "cyclobutyl": "cyclobutane",
    "cyclopropyl": "cyclopropane",
    "pyridin": "pyridine",
    "pyrimidin": "pyrimidine",
    "pyrazinyl": "pyrazine",
    "pyridazin": "pyridazine",
    "pyrazol": "pyrazole",
    "imidazol": "imidazole",
    "triazol": "triazole",
    "tetrazol": "tetrazole",
    "thiazol": "thiazole",
    "isothiazol": "isothiazole",
    "oxazol": "oxazole",
    "isoxazol": "isoxazole",
    "thiadiazol": "thiadiazole",
    "oxadiazol": "oxadiazole",
    "thiophen": "thiophene",
    "furan": "furan",
    "quinolin": "quinoline",
    "indol": "indole",
    "benzimidazol": "benzimidazole",
    "tetrahydrofuran": "tetrahydrofuran",
    "tetrahydropyran": "tetrahydropyran",
    "oxetan": "oxetane",
    "azetidin": "azetidine",
    "pyrrolidin": "pyrrolidine",
    "piperidin": "piperidine",
    "piperazin": "piperazine",
    "morpholin": "morpholine",
    "methyl": "methane",
    "ethyl": "ethane",
    "propyl": "propane",
    "butyl": "butane",
    "pentyl": "pentane",
    "hexyl": "hexane",
    "benzothiadiazin": "benzothiadiazine",
    "benzonitrile": "benzonitrile",
}

#: Terminal group -> SMILES whose FIRST atom makes the outward bond.
_TERMINALS: dict[str, str] = {
    "fluoro": "[*:1]F",
    "chloro": "[*:1]Cl",
    "bromo": "[*:1]Br",
    "iodo": "[*:1]I",
    "methyl": "[*:1]C",
    "ethyl": "[*:1]CC",
    "propyl": "[*:1]CCC",
    "isopropyl": "[*:1]C(C)C",
    "butyl": "[*:1]CCCC",
    "tert-butyl": "[*:1]C(C)(C)C",
    "methoxy": "[*:1]OC",
    "ethoxy": "[*:1]OCC",
    "propoxy": "[*:1]OCCC",
    "hydroxy": "[*:1]O",
    "amino": "[*:1]N",
    "cyano": "[*:1]C#N",
    "nitro": "[*:1]N(=O)=O",
    "trifluoromethyl": "[*:1]C(F)(F)F",
    "difluoromethyl": "[*:1]C(F)F",
    "fluoromethyl": "[*:1]CF",
    "dimethylamino": "[*:1]N(C)C",
    "methoxymethyl": "[*:1]COC",
    "hydroxymethyl": "[*:1]CO",
    "methylsulfonyl": "[*:1]S(=O)(=O)C",
    "sulfamoyl": "[*:1]S(=O)(=O)N",
    "methylsulfonamido": "[*:1]NS(=O)(=O)C",
    "methanesulfonamido": "[*:1]NS(=O)(=O)C",
}

#: Greek multipliers distribute one printed group over several locants.
_MULTIPLIERS = {"di": 2, "tri": 3, "tetra": 4, "bis": 2, "tris": 3, "tetrakis": 4}

#: Carstens word prefixes are word parts, not locants; only these survive the
#: OCR hyphen repair, and ``o-/m-/p-tolyl`` is rewritten as a locant afterwards.
_CARSTENS = ("o", "m", "p", "n", "tert", "sec", "iso", "cis", "trans", "neo")
_TOLYL_LOCANT = {"o": "2", "m": "3", "p": "4"}
_TOLYL_RE = re.compile(r"(?<![a-z])(?P<carstens>[omp])-tolyl")

_PREFIX_LOCANT_RE = re.compile(r"^(\d+(?:,\d+)*)-(?=[A-Za-z(\[])")


class _UnparsedError(Exception):
    """The printed string is outside the grammar; nothing is produced."""


# ── name normalization ────────────────────────────────────────────────────
def _join_ocr_hyphens(text: str, keep_prefixes: bool) -> str:
    """Undo the hyphens an OCR line break leaves inside a chemical word.

    A printed locant hyphen is always followed by a digit or an opening bracket
    (``pyridin-2-yl``, ``5-(2-chloro``), so a hyphen between two letters is a
    line break (``thiadi-azine``, ``methyl-amino``) — unless the word before it
    is a Carstens prefix (``iso-propyl``, ``tert-butyl``, ``o-tolyl``).
    """
    out: list[str] = []
    for index, char in enumerate(text):
        if (
            char == "-"
            and index > 0
            and text[index - 1].islower()
            and index + 1 < len(text)
            and text[index + 1].islower()
        ):
            # Both sides lowercase: a locant hyphen is followed by a digit or an
            # opening bracket, and ``4H-``/``N-`` print an uppercase letter, so
            # this one is a line break.
            word = re.search(r"([A-Za-z]+)$", text[:index])
            left = word.group(1).lower() if word else ""
            if not (keep_prefixes and left in _CARSTENS):
                continue
        out.append(char)
    joined = "".join(out)
    # ``isopropy-1phenyl`` / ``methy1``: an OCR ``l`` printed as a digit.
    joined = re.sub(r"(?<=[a-z])-1(?=[a-z])", "l", joined)
    return re.sub(r"(?<=[a-z])1(?![a-z0-9])", "l", joined)


_FUSED_CORE_RE = re.compile(
    r"(?:4H-)?benzo\s*\[\s*e\s*\]\s*\[\s*1\s*,\s*2\s*,\s*4\s*\]\s*thiadiazin", re.I
)
_DIOXIDE_RE = re.compile(r"(?:^|[-\s])1\s*,\s*1\s*-di(?:oxide|oxido)(?=[-\s]|$)", re.I)


def _normalize(text: str, keep_prefixes: bool) -> str:
    """Rewrite a printed name into the grammar's own spelling.

    Only layout is touched: OCR line breaks, the fused ring phrase this corpus
    writes for one bicycle, and the ``1,1-dioxide`` it appends to that bicycle.
    """
    if not text:
        return ""
    text = text.replace("\u00ad", "").replace("\u2044", "/")
    text = re.sub(r"\s*,\s*", ",", text)
    text = re.sub(r"\[\s*", "[", text)
    text = re.sub(r"\s*\]", "]", text)
    text = re.sub(r"\s+", " ", text).strip()
    # Hyphen repair first: the fused ring phrase itself is a word OCR splits
    # (``thiadi-azine``), so it is only recognizable once the breaks are gone.
    text = _join_ocr_hyphens(text, keep_prefixes=keep_prefixes)
    text = _DIOXIDE_RE.sub(" ", text)
    text = _FUSED_CORE_RE.sub("benzothiadiazin", text)
    text = re.sub(r"-?\s*benzothiadiazin", "benzothiadiazin", text, flags=re.I)
    text = re.sub(r"\)\s*amino", ")amino", text)
    # Dropping the fused-ring phrase and ``1,1-dioxide`` leaves the spacing they
    # occupied; a substituent printed after them would stay separated from its
    # parent (``thiadiazin-3-yl)amino) methyl)`` -> ``)amino)methyl)``).
    text = re.sub(r"\)\s+", ")", text)
    text = re.sub(r"\(\s+", "(", text)
    text = re.sub(r"(?<=[0-9])\s*,\s*(?=[0-9])", ",", text)
    return re.sub(r"\s+", " ", text).strip(" -")


def normalize_name(text: str) -> str:
    """The grammar's own spelling of a printed name."""
    return _normalize(text, keep_prefixes=False)


def _tolyl_to_locant(text: str) -> str:
    """``o-tolyl`` -> ``2-methylphenyl``."""
    return _TOLYL_RE.sub(
        lambda match: f"{_TOLYL_LOCANT[match.group('carstens').lower()]}-methylphenyl",
        text,
    )


# ── template construction ─────────────────────────────────────────────────
def _add_dummy(mol, locant: int, index: int):
    """``mol`` with a ``*:<locant>`` bonded to atom ``index``, or ``None``.

    An aromatic ``[nH]`` lends its hydrogen to the new bond; the count is
    remembered on the dummy so ``_finish`` can restore it when the locant turns
    out unsubstituted. A locant the parent cannot carry (an aromatic nitrogen
    that already owns its lone pair) yields ``None`` instead of an invalid
    molecule.
    """
    work = Chem.RWMol(mol)
    anchor = work.GetAtomWithIdx(index)
    carried = 0
    if (
        anchor.GetSymbol() == "N"
        and anchor.GetIsAromatic()
        and anchor.GetTotalNumHs() > 0
    ):
        carried = anchor.GetNumExplicitHs() or 1
        anchor.SetNumExplicitHs(0)
        anchor.SetNoImplicit(True)
    dummy = Chem.Atom(0)
    dummy.SetAtomMapNum(locant)
    dummy.SetIntProp("_carriedH", carried)
    new_index = work.AddAtom(dummy)
    work.AddBond(index, new_index, Chem.BondType.SINGLE)
    out = work.GetMol()
    try:
        Chem.SanitizeMol(out)
    except Exception:  # noqa: BLE001 - sanitize failure yields no structure
        return None
    return out


def _parent_template(key: str):
    """The parent molecule with a dummy on every substitutable locant."""
    smiles, locants, _ = _PARENTS[key]
    base = Chem.MolFromSmiles(smiles)
    if base is None:
        return None
    mol = base
    for locant in sorted(locants):
        candidate = _add_dummy(mol, locant, locants[locant])
        if candidate is not None:
            mol = candidate
    return mol


def _bond_dummy(parent, locant: int, group, group_attach: int, keep: bool):
    """Bond the parent atom carrying dummy ``locant`` to the group atom that
    carries dummy ``group_attach``.

    Only the parent's dummy is consumed. ``keep`` also spares the parent's own
    dummy — a group taking a locant-less prefix (``methylamino``: a methyl on
    the amino nitrogen) must keep its outward attach point free.
    """
    offset = parent.GetNumAtoms()
    work = Chem.RWMol(Chem.CombineMols(parent, group))
    dummy_parent = dummy_group = None
    for atom in work.GetAtoms():
        if atom.GetAtomicNum() != 0:
            continue
        number = atom.GetAtomMapNum()
        if atom.GetIdx() < offset and number == locant and dummy_parent is None:
            dummy_parent = atom.GetIdx()
        elif atom.GetIdx() >= offset and number == group_attach and dummy_group is None:
            dummy_group = atom.GetIdx()
    if dummy_parent is None:
        raise _UnparsedError(f"locant {locant} does not exist on this parent")
    if dummy_group is None:
        raise _UnparsedError(f"attach point {group_attach} missing on {group!r}")
    anchor_parent = work.GetAtomWithIdx(dummy_parent).GetNeighbors()[0].GetIdx()
    anchor_group = work.GetAtomWithIdx(dummy_group).GetNeighbors()[0].GetIdx()
    work.AddBond(anchor_parent, anchor_group, Chem.BondType.SINGLE)
    if not keep:
        work.RemoveAtom(dummy_parent)
    return work.GetMol()


def _finish(mol) -> str | None:
    """Drop the remaining dummies (an unsubstituted locant is a hydrogen)."""
    work = Chem.RWMol(mol)
    carried: list[tuple[int, int]] = []
    for atom in work.GetAtoms():
        if atom.GetAtomicNum() != 0 or not atom.HasProp("_carriedH"):
            continue
        hz = atom.GetIntProp("_carriedH")
        if hz:
            carried.append((atom.GetNeighbors()[0].GetIdx(), hz))
    doomed = sorted(
        atom.GetIdx() for atom in work.GetAtoms() if atom.GetAtomicNum() == 0
    )
    for index in reversed(doomed):
        work.RemoveAtom(index)
    for anchor, hz in carried:
        # ``RemoveAtom`` shifts every later index down, so an anchor recorded
        # before the removals no longer names the same atom: it either runs off
        # the end (RDKit Range Error) or, worse, silently returns a different
        # atom and restores the hydrogen onto the wrong neighbour. Re-index by
        # counting how many removed positions sat below it.
        live = anchor - sum(1 for index in doomed if index < anchor)
        atom = work.GetAtomWithIdx(live)
        atom.SetNoImplicit(True)
        atom.SetNumExplicitHs(atom.GetNumExplicitHs() + hz)
    out = work.GetMol()
    try:
        Chem.SanitizeMol(out)
        return Chem.MolToSmiles(out)
    except Exception:  # noqa: BLE001 - sanitize/serialize failure yields no SMILES
        return None


# ── the grammar ───────────────────────────────────────────────────────────
def _closing(text: str, start: int) -> int:
    depth = 0
    for index in range(start, len(text)):
        if text[index] in "([":
            depth += 1
        elif text[index] in ")]":
            depth -= 1
            if depth == 0:
                return index
    return -1


def _unwrap(text: str) -> str:
    text = text.strip()
    while text.startswith("("):
        end = _closing(text, 0)
        if end != len(text) - 1:
            break
        text = text[1:-1].strip()
    return text


def _split_prefixes(text: str) -> list[tuple[list[str], str]]:
    """Split ``2-chloro-3-fluoro`` into ``[(['2'],'chloro'), (['3'],'fluoro')]``.

    A bracketed group keeps the word that follows it — ``(2-fluoroethyl)amino``
    is one substituent (an amino whose nitrogen carries the alkyl), not two.
    """
    tokens: list[tuple[list[str], str]] = []
    rest = text.strip("- ").strip()
    while rest:
        locants: list[str] = []
        match = _PREFIX_LOCANT_RE.match(rest)
        if match is not None:
            locants = match.group(1).split(",")
            rest = rest[match.end() :]
        if rest.startswith("("):
            end = _closing(rest, 0)
            if end < 0:
                raise _UnparsedError(f"unbalanced bracket in {text!r}")
            tail = end + 1
            word = re.match(r"[A-Za-z]+", rest[tail:])
            if word is not None:
                tail += word.end()
            # ``(thiazol-2-yl)ethyl`` keeps its brackets: the word after the
            # group is the group's own parent, not the outer substituent's.
            word_text = rest[end + 1 : tail]
            fragment = f"({rest[1:end]}){word_text}" if word_text else rest[1:end]
            tokens.append((locants, fragment))
            rest = rest[tail:].lstrip("- ").strip()
            continue
        boundary = re.search(r"-(?=\d+(?:,\d+)?-(?!yl$)[A-Za-z(\[])", rest)
        cut = boundary.start() if boundary else len(rest)
        fragment, rest = rest[:cut], rest[cut:]
        rest = rest.lstrip("- ").strip()
        fragment = fragment.strip("- ").strip()
        if fragment:
            tokens.append((locants, fragment))
    return tokens


def _expand_multiplier(fragment: str, count: int) -> list[str] | None:
    """``difluoro`` over two locants -> ``['fluoro', 'fluoro']``."""
    lowered = fragment.lower()
    for prefix, multiplier in sorted(
        _MULTIPLIERS.items(), key=lambda item: -len(item[0])
    ):
        if lowered.startswith(prefix) and multiplier == count:
            return [fragment[len(prefix) :]] * multiplier
    return None


_STEM_RE = re.compile(
    r"(?P<stem>" + "|".join(sorted(_STEMS, key=len, reverse=True)) + r")e?"
    r"(?:-(?P<yl>\d+)-yl)?$"
)
_TERMINAL_RE = re.compile(
    r"(?P<stem>" + "|".join(sorted(_TERMINALS, key=len, reverse=True)) + r")$"
)
_H_MARK_RE = re.compile(r"(?:^|-)\d{1,2}[Hh](?=-|$)")
#: A stereo descriptor names a configuration, not a substituent; the drawings the
#: corpus stores are unspecified at those centres, so it is dropped before parsing.
_STEREO_RE = re.compile(r"(?:^|-)\(?\d+[RS](?:,\d+[RS])*\)(?=-|$)")


def _parse(text: str):
    """(molecule carrying locant dummies, outward attach locant) for a group."""
    text = _unwrap(text)
    text = _STEREO_RE.sub("", _H_MARK_RE.sub("", text)).strip("- ").strip()
    if not text:
        raise _UnparsedError("empty substituent")
    if text in _TERMINALS:
        return [Chem.MolFromSmiles(_TERMINALS[text]), 1]
    stem_match = _STEM_RE.search(text)
    terminal_match = _TERMINAL_RE.search(text)
    use_stem = stem_match is not None and (
        terminal_match is None or stem_match.start() <= terminal_match.start()
    )
    if use_stem:
        match = stem_match
        parent_key: str | None = _STEMS[match.group("stem")]
    elif terminal_match is not None:
        match = terminal_match
        parent_key = None
    else:
        raise _UnparsedError(f"no parent in {text!r}")
    if parent_key is not None:
        default_attach = _PARENTS[parent_key][2]
        attach = int(match.group("yl")) if match.group("yl") else default_attach
        mol = _parent_template(parent_key)
    else:
        attach = 1
        mol = Chem.MolFromSmiles(_TERMINALS[match.group("stem")])
    if mol is None:
        raise _UnparsedError(f"unbuildable parent in {text!r}")
    prefix = text[: match.start()].strip("- ").strip()
    if not prefix:
        return [mol, attach]
    # Flatten the printed prefixes into (locant, fragment) pairs first: the same
    # locant may appear in two tokens (``2-hydroxy-2-methylpropyl``) and the
    # parent's dummy must survive until the last substituent has taken it.
    flat: list[tuple[str, str]] = []
    for locants, fragment in _split_prefixes(prefix):
        names = _expand_multiplier(fragment, len(locants)) if locants else None
        if names is not None and names[0] != fragment:
            flat.extend(zip(locants, names, strict=True))
            continue
        if not locants:
            flat.append(("", fragment))
            continue
        flat.extend((locant, fragment) for locant in locants)
    pending: list[tuple[Any, int]] = []
    for position, (locant, fragment) in enumerate(flat):
        sub_mol, sub_attach = _parse(fragment)
        for held_mol, held_attach in pending:
            sub_mol = _bond_dummy(sub_mol, sub_attach, held_mol, held_attach, keep=True)
        pending = []
        if not locant:
            pending.append((sub_mol, sub_attach))
            continue
        reusable = any(later == locant for later, _ in flat[position + 1 :] if later)
        # ``1-(thiazol-2-yl)ethyl`` substitutes at the very locant that makes the
        # group's outward bond, so that dummy is never spent.
        mol = _bond_dummy(
            mol,
            int(locant),
            sub_mol,
            sub_attach,
            keep=reusable or int(locant) == attach,
        )
    for held_mol, held_attach in pending:
        mol = _bond_dummy(mol, attach, held_mol, held_attach, keep=True)
    return [mol, attach]


def english_structure(name: str) -> str | None:
    """Canonical SMILES for a printed English substitutive name, or ``None``."""
    for keep_prefixes in (False, True):
        candidate = _tolyl_to_locant(_normalize(name, keep_prefixes=keep_prefixes))
        try:
            mol, _ = _parse(candidate)
        except _UnparsedError:
            continue
        except Exception:  # noqa: BLE001 - unparseable name candidate is skipped
            continue
        smiles = _finish(mol)
        if smiles:
            return smiles
    return None


# ── the Chinese family this corpus also prints ────────────────────────────
_ZH_HETEROARYL: dict[str, str] = {
    "6-氯-2-(三氟甲基)喹啉-4-基": "c4cc(C(F)(F)F)nc5ccc(Cl)cc45",
    "3-氯吡啶-2-基": "c4ncccc4Cl",
    "咪唑并[1,2-a]吡啶-5-基": "c4cccc5nccn45",
    "2-(三氟甲基)咪唑并[1,2-a]吡啶-5-基": "c4cccc5nc(C(F)(F)F)cn45",
    "2-甲基-2H-吡唑并[3,4-d]哒嗪-4-基": "c4ccnn4C",
    "1-甲基-1H-吡唑并[3,4-c]吡啶-5-基": "c4cc5c(cn4)cnn5C",
}
_ZH_DIAMINE: dict[str, str] = {
    "(1S,3R)": "C1[C@@H](N{A})C[C@H](N{B})CC1",
    "(1R,3S)": "C1[C@H](N{A})C[C@@H](N{B})CC1",
}
_ZH_MONO: dict[str, str] = {
    "(1S,3R)": "C1[C@@H](N{A})C[C@H](N)CC1",
    "(1R,3S)": "C1[C@H](N{A})C[C@@H](N)CC1",
}


def chinese_structure(name: str) -> str | None:
    """Assemble the cyclohexane-1,3-diamine a Chinese heading names."""
    text = normalize_name(name)
    stereo = (
        "(1S,3R)" if "(1S,3R)" in text else ("(1R,3S)" if "(1R,3S)" in text else "")
    )
    if not stereo:
        return None
    groups: list[str] = []
    for locant in ("N1-", "N¹-", "N3-", "N³-"):
        index = text.find(locant)
        if index < 0:
            continue
        start = index + len(locant)
        if start >= len(text) or text[start] != "(":
            continue
        groups.append(text[start + 1 : _closing(text, start)].strip())
    radicals: list[str] = []
    for group in groups:
        radical = _ZH_HETEROARYL.get(group) or _ZH_HETEROARYL.get(_unwrap(group))
        if radical is None:
            return None
        radicals.append(radical)
    if len(radicals) == 1:
        return _finish(Chem.MolFromSmiles(_ZH_MONO[stereo].format(A=radicals[0])))
    if len(radicals) == 2:
        return _finish(
            Chem.MolFromSmiles(_ZH_DIAMINE[stereo].format(A=radicals[0], B=radicals[1]))
        )
    return None


def structure_from_name(name: str) -> str | None:
    """Canonical SMILES for a printed name, or ``None`` when unsupported."""
    if not name:
        return None
    for parser in (english_structure, chinese_structure):
        smiles = parser(name)
        if smiles:
            return smiles
    return None


def repair_hyphenation(text: str) -> str:
    """Undo the hyphens an OCR line break leaves inside a chemical word."""
    return _join_ocr_hyphens(text.replace("\u00ad", ""), keep_prefixes=False)


# ── binding ───────────────────────────────────────────────────────────────
def _example_keys(reference_key: str, reference_type: str) -> list[str]:
    """The name keys a reading's designation may be filed under."""
    key = reference_key.strip()
    if not key:
        return []
    keys = [key]
    example = f"@example:{key}"
    if example not in keys:
        keys.append(example)
    if reference_type == "example" and example in keys:
        keys.remove(example)
        keys.insert(0, example)
    return keys


def bind_name_matches(
    measurements: Sequence[Mapping[str, Any]],
    names: Sequence[Mapping[str, Any]],
    candidates: Sequence[Any],
) -> int:
    """Attach ``mol_id`` where a printed name resolves to a stored structure.

    The link is the name: the reading cites ``Example 11``, the heading prints
    compound 11's systematic name, and that name parses to a structure the
    document already stores. Nothing is created and nothing is guessed — a name
    the grammar does not cover, or one that parses to a structure this document
    never stored, leaves the reading exactly as it was.
    """
    by_key: dict[str, str] = {}
    for item in names:
        key = str(item.get("label_key") or "").strip()
        name = str(item.get("name_clean") or item.get("name_raw") or "").strip()
        if key and name:
            by_key.setdefault(key, name)
    if not by_key:
        return 0

    stored: set[str] = set()
    for candidate in candidates:
        smiles = str(getattr(candidate, "canonical_smiles", "") or "").strip()
        if smiles and "*" not in smiles:
            stored.add(smiles)
    if not stored:
        return 0

    bound = 0
    unparsed = 0
    unowned = 0
    named = 0
    for measurement in measurements:
        if measurement.get("mol_id"):
            continue
        provenance = measurement.get("provenance")
        provenance = provenance if isinstance(provenance, Mapping) else {}
        keys = _example_keys(
            str(provenance.get("reference_key") or ""),
            str(provenance.get("reference_type") or ""),
        )
        name = next((by_key[key] for key in keys if key in by_key), "")
        if not name:
            continue
        named += 1
        smiles = structure_from_name(name)
        if smiles is None:
            unparsed += 1
            continue
        if smiles not in stored:
            unowned += 1
            continue
        measurement["mol_id"] = smiles
        bound += 1
    if unparsed or unowned:
        # The reading's own name is unreadable or names a compound this document
        # never drew; both are worth seeing, and neither is a binding failure
        # that a re-run could repair on its own.
        logger.info(
            "Patent name->structure: %d of %d named reading(s) unbound "
            "(%d outside the grammar, %d naming an unstored structure)",
            unparsed + unowned,
            named,
            unparsed,
            unowned,
        )
    return bound


__all__ = [
    "bind_name_matches",
    "chinese_structure",
    "english_structure",
    "normalize_name",
    "repair_hyphenation",
    "structure_from_name",
]
