from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from mbforge.domain.activity import UNIT_PATTERN
from mbforge.foundation.logger import get_logger
from mbforge.service.pipeline.activity.normalization import (
    METRIC_TOKEN_RE,
    extract_qualitative_legend,
    find_activity_metrics,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from mbforge.service.pipeline.activity.extraction import ActivityRecord

logger = get_logger("mbforge.service.pipeline.activity.parsing.tables")

_NUMERIC_RE = re.compile(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?")
_ACTIVITY_HEADER_RE = re.compile(
    r"(?<![A-Za-z])(?:p\s*(?:IC|EC|ED|GI|AC|CC)\s*\d+|"
    r"(?:IC|EC|ED|GI|AC|CC)\s*\d+|p\s*K[di]|K[di])"
    r"(?![A-Za-z])|%?\s*(?:inhibition|activation|potency|activity|response)\b|"
    r"(?:抑制|活性|抑制率|激动|拮抗)|"
    # Pharmacokinetic endpoints printed in a header row.
    r"(?<![A-Za-z])(?:Cmax|AUC0?-?t|T1/2)(?![A-Za-z])|半衰期|"
    r"\+{2,4}|\b(?:active|inactive|weak|moderate|strong|ND|NA|NT)\b",
    re.IGNORECASE,
)
_ACTIVITY_VALUE_RE = re.compile(
    rf"(?:<|>|~|=|≤|≥)?\s*\d+(?:\.\d+)?\s*"
    rf"(?:{UNIT_PATTERN})\b|"
    r"\+{2,4}|[十]{2,4}|"
    r"\b(?:active|inactive|weak|moderate|strong|ND|NA|NT)\b",
    re.IGNORECASE,
)
_TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?\s*:?-{3,}")
_HEADER_UNIT_RE = re.compile(
    # ``%`` is punctuation, so a leading ``\b`` never matches inside ``(%)`` or
    # ``抑制率 (%)`` — the target-qualified CN headers print the unit exactly there.
    r"%|\b(?:nM|μM|uM|mM|pM|M|fold|x)\b|"
    # Pharmacokinetic units are compound (``ng/mL``, ``h*ng/mL``) and must be
    # read as one unit, not as the ``M`` inside them.
    r"h\*ng/mL|ng/mL|\bmin\b",
    re.IGNORECASE,
)
_QUALITATIVE_CELL_RE = re.compile(
    r"^(?:\+{1,4}|[十]{1,4}|active|inactive|weak|moderate|strong|nd|na|nt|[a-d])$",
    re.IGNORECASE,
)
#: A published "no data" marker. It is a missing value, not an inactivity grade
#: and not a zero; the cell is counted as handled but produces no measurement.
#:
#: A printed dash is the same statement in typographic form, and it is common in
#: patent SAR tables (``pEC50 | pKd`` with no Kd measured). The dash set covers
#: what OCR actually returns for it: em/en dash, minus sign, katakana prolonged
#: sound, half/full-width hyphen and the CJK ``一`` that a one-stroke dash reads
#: as. Without these a dash cell counted as *unreadable*, and
#: ``_simple_activity_table_is_complete`` then discarded the whole table —
#: measured on US20250289792A1 p71, where 15 dash cells withheld 71 readings
#: whose values were all present and readable.
_MISSING_VALUE_RE = re.compile(r"^(?:ND|NA|NT|[\-–—−ー－一]+)$", re.IGNORECASE)
#: One printed value expression: a comparator, a number, an optional error term
#: (``± SEM``) and an optional parenthetical percentage. A cell that prints two
#: of them holds two readings the layout merged into one cell, so neither can
#: be attributed to the row without guessing.
_VALUE_EXPRESSION_RE = re.compile(
    r"(?:<=|>=|<|>|=|~|≤|≥|≈)?\s*\d+(?:\.\d+)?"
    r"(?:\s*±\s*\d+(?:\.\d+)?)?"
    r"(?:\s*\(\s*[+-]?\d+(?:\.\d+)?\s*%\s*\))?"
)
# A data row starts with a compound designation. Chemical fragments OCR'd out of
# a structure column (``H3C``, ``N.``), prose, and qualitative symbols are not
# designations, so a value beside them stays unattributed instead of being
# attached to a compound that never owned it.
_DESIGNATION_CODE_RE = re.compile(r"^[A-Za-z]{1,4}\d{2,}[A-Za-z]?$")
_DESIGNATION_CJK_RE = re.compile(r"^(?=.*\d)[\w\u4e00-\u9fff\-–.()（）]{1,32}$")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_STANDALONE_VALUE_RE = re.compile(
    rf"^(?:<|>|~|=|≤|≥)?\s*[-+]?\d+(?:\.\d+)?\s*"
    rf"(?:{UNIT_PATTERN})?\s*$|^[+十]{{1,4}}$|^[A-Da-d]$",
    re.IGNORECASE,
)
_LABEL_HEADER_RE = re.compile(
    r"(?:compound|example|molecule|no\b|编号|实施例|化合物|code)", re.IGNORECASE
)
#: A header cell that *is* the designation column (``Ex.``), not a metric that
#: happens to sit beside one. A spanning assay title above the metric row lends
#: every column a metric, and without this the Ex. column becomes a value column:
#: measured on US20250289792A1, whose 104 readings contained 49 copies of the
#: example number read as a "potency" value with the target ``Ex.``.
_BARE_DESIGNATION_HEADER_RE = re.compile(
    r"^(?:ex\.?|example(?:\s*(?:no\.?|#|number))?|no\.?|"
    r"compound(?:\s*(?:no\.?|#|number|id))?|cmpd|cpd|code|"
    r"编号|实施例(?:编号)?|化合物(?:编号)?)$",
    re.IGNORECASE,
)
_ASSAY_HEADER_RE = re.compile(r"\b(?:FLIPR|HTRF|IP1|assay)\b|arrestin", re.IGNORECASE)
#: Data rows one refused-table task carries. Two rows per task turned a single
#: document's refused tables into 192 separate gaps — a model turn each — while an
#: answer may return 200 items. Eight rows stay well inside the contract's
#: 4000-character excerpt cap and settle a table in a few tasks.
TABLE_ROWS_PER_GAP = 8

#: A label column whose header states that its rows are *example* numbers. The cell
#: prints the number alone (``实施例编号 | 2``), so the header is the only place the
#: key space can come from.
_EXAMPLE_LABEL_HEADER_RE = re.compile(
    r"(?:example|实施例|実施例|制备例)", re.IGNORECASE
)


@dataclass(frozen=True)
class _HeaderColumn:
    """One flattened header column of a table."""

    index: int
    text: str
    metric: str | None
    unit: str
    target: str | None
    is_label: bool


@dataclass(frozen=True)
class _TableLayout:
    """Flattened view of one activity table.

    Published tables span a metric header across sibling columns and repeat
    ``(label, value)`` column pairs inside a single row. Resolving both here
    keeps the parser and the completeness check from disagreeing about what the
    table declares.
    """

    columns: list[_HeaderColumn]
    data_rows: list[list[str]]
    pairs: list[tuple[int, int]]
    #: True when the "header" row was really the table's first data row: a
    #: headerless grade table prints ``| 2 | A |`` as its first line, and the
    #: reader promotes that line to the header because a Markdown table has no
    #: other place to put column names. The row is a reading, not a label.
    header_is_data: bool = False


def _is_activity_table(table_md: str, legend: Mapping[str, str] | None = None) -> bool:
    """Return whether a Markdown table contains activity signals.

    A table is eligible when its first rows contain an activity header or any
    value with a recognized activity unit. Layout validation happens separately;
    an ambiguous activity table remains eligible for an evidence-scoped LLM gap.
    """
    rows = [row for row in table_md.split("\n") if row.strip()]
    if len(rows) < 2 or not any(_TABLE_SEPARATOR_RE.match(row) for row in rows[1:3]):
        return False
    sample = _normalize_table_markup("\n".join(rows[:5]))
    if _ACTIVITY_HEADER_RE.search(sample) or _ACTIVITY_VALUE_RE.search(table_md):
        return True
    # A headerless grade table states no endpoint and prints only letters, so
    # neither probe fires. Its legend is the evidence that it is an activity
    # table: the caller passes the same map it will read the grades with.
    if not legend:
        return False
    return _graded_table_metric(table_md, legend) is not None


#: Table families that are never activity tables, whatever else they mention.
#: A reagent list names the target (``MRGPRX2-CHO``) and a synthesis table names
#: ``Compound E098``, so a loose signal probe fires on both; their headers are
#: what settle the question. Incubation-condition tables (``肝微粒体``) state how
#: a sample was handled, not what it measured.
_NON_ACTIVITY_TABLE_RE = re.compile(
    r"(?:试剂|耗材|材料|批号|合成|制备|表征|收率|产率|原料|孵育|微粒体|受试化合物|"
    r"reagents?|materials?|suppliers?|synthes(?:is|ized|es)|prepar(?:ation|ed)|"
    r"characteriz|yields?|incubat|microsom|NADPH|NMR|LCMS|HPLC|MS\b)",
    re.IGNORECASE,
)

#: Value evidence for the *gate*: an unambiguous activity unit, a percentage, or
#: a qualitative bin. Bare ``M`` is excluded — structure fragments OCR to
#: ``0 m``, and that is not a reading.
_GATE_VALUE_RE = re.compile(
    r"(?:<|>|~|=|≤|≥)?\s*\d+(?:\.\d+)?\s*(?:nM|μM|uM|mM|pM|%)\b|"
    r"\+{2,4}|[十]{2,4}|"
    r"\b(?:active|inactive|weak|moderate|strong|ND|NA|NT)\b",
    re.IGNORECASE,
)


def looks_like_activity_table(raw_text: str) -> bool:
    """Return whether raw table evidence is an activity table we failed to read.

    This is the gate for *reporting a refusal*: a table that merely names a
    target or a compound is not a gap. Structural activity evidence — an
    activity header or a value carrying a recognized activity unit — qualifies,
    and a recognized non-activity family settles the other way.
    """
    rows = [row for row in str(raw_text).split("\n") if row.strip()]
    if len(rows) < 2:
        return False
    head = _normalize_table_markup("\n".join(rows[:5]))
    if _NON_ACTIVITY_TABLE_RE.search(head):
        return False
    return bool(
        _ACTIVITY_HEADER_RE.search(head)
        or _GATE_VALUE_RE.search(raw_text)
        or (
            _LABEL_HEADER_RE.search(head)
            and _ASSAY_HEADER_RE.search(head)
            and _NUMERIC_RE.search(raw_text)
        )
    )


def _normalize_table_markup(text: str) -> str:
    """Normalize lightweight LaTeX/MathJax emitted inside table cells.

    Scanned-table OCR commonly returns headers such as
    ``${\\mathrm{{IC}}}_{50}(\\mathrm{{nM}})$``.  The semantic signal is
    still deterministic, but the raw markup does not match the activity
    header regex.  This helper only removes presentation markup; it does not
    infer a value or repair a cell.
    """
    normalized = re.sub(r"\\(?:mathrm|text|operatorname|left|right)\s*", "", str(text))
    normalized = re.sub(r"\\[A-Za-z]+\s*", " ", normalized)
    normalized = normalized.replace("{", "").replace("}", "")
    normalized = normalized.replace("$", "")
    normalized = re.sub(r"(?<=[A-Za-z])[_\s]*(?=\d)", "", normalized)
    normalized = normalized.replace("_", " ").replace("\\", " ")
    return " ".join(normalized.split())


def _split_pipe_row(line: str) -> list[str]:
    """Split one Markdown table row while preserving trimmed cell text."""
    stripped = line.strip()
    if not (stripped.startswith("|") and stripped.endswith("|")):
        return []
    return [cell.strip().replace(r"\|", "|") for cell in stripped[1:-1].split("|")]


def _fill_spanned_cells(cells: Sequence[str]) -> list[str]:
    """Carry a spanned header cell into the empty siblings to its right."""
    filled: list[str] = []
    carried = ""
    for cell in cells:
        text = _normalize_table_markup(cell)
        if text:
            carried = text
        filled.append(text or carried)
    return filled


def _clean_target(text: str) -> str | None:
    """Return a header cell's assay target with metric/unit noise removed."""
    target = METRIC_TOKEN_RE.sub(" ", text.replace("拮抗剂", " "))
    target = _HEADER_UNIT_RE.sub(" ", target)
    target = re.sub(r"[()\[\]{}$,:;]", " ", target)
    target = re.sub(
        r"(?i)\b(?:result|results|activity|assay|value|compound|number|antagonist)\b",
        " ",
        target,
    )
    # A footnote marker and the error-term label are not part of the assay name:
    # ``IC50 ± [μM]a (% inhibition ± SEM)c`` names the assay in the rest.
    target = re.sub(r"(?i)\b(?:SEM|SD)\b", " ", target)
    target = target.replace("±", " ")
    target = re.sub(r"(?<![A-Za-z0-9])[a-d](?![A-Za-z0-9])", " ", target)
    cleaned = " ".join(target.split())
    # ``抑制% (300 nM)`` leaves the concentration behind, and a bare number states a
    # condition rather than an assay target.
    if not cleaned or cleaned.isdigit() or cleaned in {"活性", "结果", "数值"}:
        return None
    return cleaned


def _activity_header_columns(
    header_cells: list[str],
) -> list[tuple[int, str, str, str | None]]:
    """Return ``(column, metric, unit, target)`` tuples from a table header."""
    columns: list[tuple[int, str, str, str | None]] = []
    for column, raw_cell in enumerate(_fill_spanned_cells(header_cells)):
        cell = raw_cell
        metrics = find_activity_metrics(cell)
        if not metrics:
            continue
        # A named endpoint beats surrounding words like "antagonist activity".
        metric = next(
            (
                name
                for name in metrics
                if re.fullmatch(r"p?(?:(?:IC|EC|ED|GI|AC|CC)\d+|K[di])", name)
            ),
            metrics[0],
        )
        unit_match = _HEADER_UNIT_RE.search(cell)
        columns.append(
            (
                column,
                metric,
                unit_match.group(0) if unit_match else "",
                _clean_target(cell),
            )
        )
    return columns


def _metric_of_cell(cell: str) -> tuple[str, str, str | None] | None:
    """Return ``(metric, unit, target)`` for one header cell, or ``None``.

    A published table may print the metric in a row other than the one the
    layout treats as the header: a US application prints the assay name in a
    spanning title row and ``IC50 ± [μM]`` in the row below it.
    """
    columns = _activity_header_columns([cell])
    if not columns:
        return None
    _index, metric, unit, target = columns[0]
    return metric, unit, target


def _is_header_band_row(row: Sequence[str]) -> bool:
    """Return whether a row after the separator still belongs to the header."""
    cells = [cell for cell in row if cell.strip()]
    if not cells:
        return False
    return not any(_STANDALONE_VALUE_RE.match(cell.strip()) for cell in cells)


def _graded_table_metric(table_md: str, legend: Mapping[str, str]) -> str | None:
    """Name the endpoint of a headerless grade table, or ``None``.

    ``KR20250121245A`` p35 and ``WO2025163462A1`` p55 print a potency table as
    two headerless columns — ``| 2 | A |`` — and define the grades in the legend
    above it (``A: IC50 < 500 nM, ...``). The table states no endpoint, so the
    legend's metric is the only thing that says what an ``A`` measured.

    The legend is accepted only when it bounds an endpoint (a mobile-phase
    ``A: water with 0.1% formic acid`` defines no grade) and when *every* value
    cell is one of its symbols: a stray cell means this is not that table, and a
    guess here would attach the wrong endpoint to a reading. Returns the metric;
    the grade vocabulary itself still comes from the caller's legend map.
    """
    if not legend:
        return None
    rows = [_split_pipe_row(line) for line in table_md.splitlines() if line.strip()]
    rows = [row for row in rows if row]
    separator_index = next(
        (
            index
            for index, row in enumerate(rows)
            if _TABLE_SEPARATOR_RE.match("|" + "|".join(row) + "|")
        ),
        None,
    )
    if separator_index is None or separator_index == 0 or len(rows[0]) != 2:
        return None
    values = [
        row[1].strip()
        for row in rows[separator_index + 1 :]
        if len(row) == 2 and row[1].strip()
    ]
    if not values:
        return None
    # Most cells must be legend symbols. One damaged cell (``KR20250121245A``
    # p35 prints two grades as ``8``) must not discard the whole table: the
    # damaged rows abstain individually in the parser, which is what the printed
    # page supports. Requiring a plain majority keeps a table whose value column
    # is something else entirely out.
    graded = sum(1 for value in values if value in legend)
    if graded * 2 <= len(values):
        return None
    # Every legend entry of one graded table names the same endpoint; a legend
    # that mixes endpoints cannot say what a single grade column measured.
    metrics = {
        found[0]
        for description in legend.values()
        if (found := _metric_of_cell(description)) is not None
    }
    if len(metrics) != 1:
        return None
    return metrics.pop()


def _read_table_layout(
    table_md: str,
    *,
    grade_metric: str | None = None,
    grade_symbols: frozenset[str] = frozenset(),
) -> _TableLayout | None:
    """Flatten one Markdown table into header columns, pairs and data rows.

    ``grade_metric`` names the endpoint a *graded* table reports. A machine-
    translated KR/WO potency table prints its compound numbers and its grade
    letters (``A``/``B``/``C``) in two headerless columns and states what the
    grades mean in a legend on the same page (``A: IC50 < 500 nM, ...``): the
    table itself names no endpoint, so without the legend every reading in it is
    unreadable. The caller passes the legend's metric only after checking that
    every value cell is one of that legend's symbols.
    """
    rows = [_split_pipe_row(line) for line in table_md.splitlines() if line.strip()]
    rows = [row for row in rows if row]
    separator_index = next(
        (
            index
            for index, row in enumerate(rows)
            if _TABLE_SEPARATOR_RE.match("|" + "|".join(row) + "|")
        ),
        None,
    )
    if separator_index is None or separator_index == 0:
        return None

    head_rows = rows[:separator_index]
    rest = rows[separator_index + 1 :]
    # A repeated spanning title is not the column header; require an explicit
    # designation and metric in the next row before promoting it.
    if (
        rest
        and len(set(head_rows[-1])) == 1
        and _is_header_band_row(rest[0])
        and any(_LABEL_HEADER_RE.search(cell) for cell in rest[0])
        and _activity_header_columns(rest[0])
    ):
        head_rows = [rest[0]]
        rest = rest[1:]
    band = 0
    while band < len(rest) and band < 2 and _is_header_band_row(rest[band]):
        band += 1

    designation_columns = [
        i for i, cell in enumerate(head_rows[-1]) if _LABEL_HEADER_RE.search(cell)
    ]
    # A target under the designation header signals lost spans, not a new column.
    if any(
        row[i].strip() and not _LABEL_HEADER_RE.search(row[i])
        for row in rest[:band]
        for i in designation_columns
        if i < len(row)
    ):
        return None

    primary = head_rows[-1]
    #: A metric printed in one header cell spans the empty siblings to its right
    #: (``化合物编号 | IC50(nM) |  |  |``), so the metric is looked up in the
    #: filled header row.
    filled_primary = _fill_spanned_cells(primary)
    band_rows = rest[:band]
    #: Rows printed above the header row: a US table names the assay there and
    #: states the metric in the row below.
    title_rows = head_rows[:-1]

    columns: list[_HeaderColumn] = []
    header_is_data = False
    for index in range(len(primary)):
        band_cells = [row[index] for row in band_rows if index < len(row)]
        title_cells = [row[index] for row in title_rows if index < len(row)]
        metric: str | None = None
        unit = ""
        header_target: str | None = None
        metric_source = "primary"
        # The column's own header cell names its endpoint; only when it names
        # none may a band/title cell speak for the column. A spanning title names
        # the *assay* and may list several endpoints in parentheses
        # (``... Potency (pEC5o) and Binding Affinity (pKd)``): read first, it
        # donated ``pKd`` to the ``pEC50`` column, so US20250289792A1 recorded
        # five pEC50 values as pKd.
        # Order: the column's own cell, the header band printed under the
        # separator, the span-filled primary cell, and only then the title. The
        # band outranks the filled cell because a spanning assay title fills
        # every column identically, and a table that prints its real endpoint row
        # below the separator (``Ex. | pEC50 | pKd``) was otherwise read as one
        # metric repeated per column.
        metric_candidates = [
            ("primary", primary[index].strip()),
            *(("band", cell) for cell in band_cells),
            ("primary", filled_primary[index] if index < len(filled_primary) else ""),
            *(("title", cell) for cell in title_cells),
        ]
        for source, cell in metric_candidates:
            found = _metric_of_cell(cell)
            if found is not None:
                metric, unit, header_target = found
                metric_source = source
                break
        # ``Ex.`` under a spanning assay title is the designation column, not a
        # value column: the reading's label is already that cell.
        bare_designation = any(
            _BARE_DESIGNATION_HEADER_RE.fullmatch(cell.strip())
            for cell in [primary[index], *band_cells]
            if cell and cell.strip()
        )
        if bare_designation:
            metric, unit, header_target = None, "", None
        label_text = " ".join(
            part.strip() for part in [primary[index], *band_cells] if part.strip()
        )
        text = " ".join(
            part.strip()
            for part in [primary[index], *band_cells, *title_cells]
            if part.strip()
        )
        # The assay name is printed in the spanning title above the metric row;
        # the metric row carries only the endpoint, its unit and its footnotes.
        if metric_source == "primary":
            target = _clean_target(" ".join(band_cells)) or header_target
        else:
            target = (
                _clean_target(" ".join([primary[index], *band_cells])) or header_target
            )
        columns.append(
            _HeaderColumn(
                index=index,
                text=text,
                metric=metric,
                unit=unit,
                target=_clean_target(target) if (metric and target) else None,
                is_label=bare_designation
                or (bool(_LABEL_HEADER_RE.search(label_text)) and metric is None),
            )
        )

    metric_columns = [column for column in columns if column.metric]
    if not metric_columns and grade_metric:
        # A legend-graded table: the single non-label column carries the grades
        # the legend defines, so that column's metric is the legend's endpoint.
        # Only a table with exactly one candidate column qualifies; a second
        # unresolved column means the header is lost, not merely unnamed.
        # A headerless table names no column, so nothing is marked as a label
        # yet: the designation sits in the first column and the grades in the
        # next one. Requiring exactly two columns keeps this to the printed
        # shape rather than any unheaded table.
        if len(columns) != 2:
            return None
        candidate_indexes = [1]
        # Column 0 holds the compound designations and is the label; the grade
        # column is the value. The promoted header row was the first reading,
        # so it returns to the data rows below.
        source = columns[candidate_indexes[0]]
        columns = [
            _HeaderColumn(
                index=column.index,
                text=column.text,
                metric=grade_metric if index == source.index else None,
                unit=column.unit,
                target=column.target,
                is_label=index != source.index,
            )
            for index, column in enumerate(columns)
        ]
        metric_columns = [columns[source.index]]
        # A table whose first line was really its first reading prints a grade
        # there (``| 2 | A |``). One whose first line is a damaged header prints
        # something else (``KR20250121245A`` p35: ``| 京 | (1) |``), and folding
        # that back would invent a row.
        header_is_data = primary[1].strip() in grade_symbols
    label_columns = [column.index for column in columns if column.is_label] or [0]
    pairs = [
        (
            max(
                (index for index in label_columns if index < column.index),
                default=label_columns[0],
            ),
            column.index,
        )
        for column in metric_columns
    ]
    data_rows = [row for row in rest[band:] if row]
    if header_is_data:
        data_rows = [primary, *data_rows]
    return _TableLayout(
        columns=columns,
        data_rows=data_rows,
        pairs=pairs,
        header_is_data=header_is_data,
    )


def _is_positive_control_label(value: str) -> bool:
    """Whether a cell names the semantic role "measured reference control".

    A control row carries a real measurement but no compound identity. The
    label list lives in configuration so a new filing's spelling is a settings
    edit plus a regression case, not a parser change; the reading still stays
    ``reference_type="unresolved"`` because a control is not a minted compound.
    """
    from mbforge.foundation.config import load_patent_rules

    return value.strip().casefold() in {
        label.casefold() for label in load_patent_rules().positive_control_labels
    }


def _is_row_label(value: str) -> bool:
    """Return whether a cell is a compound designation a value can attach to."""
    from mbforge.foundation.config import load_patent_rules

    stripped = value.strip()
    if not stripped or len(stripped) > load_patent_rules().row_label_max_chars:
        return False
    if _QUALITATIVE_CELL_RE.fullmatch(stripped):
        return False
    if _is_positive_control_label(stripped):
        return True
    from mbforge.domain.patent import designation_key

    # The pipeline's own designation space first, so one designation is never read
    # two ways: ``实施例 30`` (the corpus prints the space) and ``Example 30`` are
    # row labels here exactly because they are designations everywhere else.
    if designation_key(stripped):
        return True
    if _DESIGNATION_CODE_RE.match(stripped):
        return True
    if _names_alternatives(stripped):
        # A cell that names two of a kind (``化合物 4-P2 or 4-P4``) leaves the
        # compound open. The value beside it is still that row's reading; which
        # of the two it is stays a reader's decision, so the row is read with
        # an unresolved reference rather than dropped.
        return True
    return bool(_DESIGNATION_CJK_RE.match(stripped) and _CJK_RE.search(stripped))


#: A printed choice between two of a kind: ``化合物 4-P2 or 4-P4``.
_ALTERNATIVE_SPLIT_RE = re.compile(r"\s+(?:or|或)\s+", re.IGNORECASE)

#: A compound or example number printed in a *column* header. A transposed
#: table names the compound there (``WO2022067094（化合物1）``, ``实施例1``) and
#: the condition in the row label (``人``).
_COLUMN_REFERENCE_RE = re.compile(
    r"(?i)(?P<kind>化合物|compound|cmpd|cpd|实施例|制备例|example)\s*#?\s*"
    r"(?P<token>[0-9]{1,4}[A-Za-z]?(?:-[A-Za-z0-9]{1,3})?)"
)


def _column_reference(text: str) -> str | None:
    """The designation a column header prints, or ``None``.

    The returned string is the printed designation in its own form
    (``化合物1`` / ``实施例1``), so the normalizer reads its space.
    """
    match = _COLUMN_REFERENCE_RE.search(text or "")
    if match is None:
        return None
    kind = match.group("kind").lower()
    if kind in {"实施例", "制备例", "example"}:
        return f"实施例{match.group('token')}"
    return f"化合物{match.group('token')}"


def _names_alternatives(stripped: str) -> bool:
    """Whether a cell names two compounds the document leaves open."""
    from mbforge.domain.patent import designation_key

    parts = [part for part in _ALTERNATIVE_SPLIT_RE.split(stripped) if part.strip()]
    if len(parts) < 2:
        return False
    return all(designation_key(part) for part in parts)


def _cell_value_count(cell: str) -> int:
    """Return how many independent value expressions a cell prints.

    ``11.6 ± 3.7`` is one reading with its error term; ``>100 (4%)`` is one
    censored reading with its inhibition; ``>100 (40%) >100 (45%)`` is two
    readings the layout merged into one cell, and neither of them can be
    attributed to the row without guessing.
    """
    text = _normalize_table_markup(cell).strip()
    if not text or _MISSING_VALUE_RE.fullmatch(text):
        return 0
    if _QUALITATIVE_CELL_RE.fullmatch(text):
        return 1
    return len(_VALUE_EXPRESSION_RE.findall(text))


def _normalize_bin_symbol(value: str) -> str:
    """Map the OCR substitution ``十`` back to the ``+`` bin symbol."""
    stripped = value.strip()
    return "+" * len(stripped) if re.fullmatch(r"[十]{1,4}", stripped) else value


def _cell_has_activity_value(cell: str) -> bool:
    """Return whether a table cell carries a quantitative/qualitative value."""
    stripped = _normalize_table_markup(cell).strip()
    if _MISSING_VALUE_RE.fullmatch(stripped):
        return False
    return bool(
        _NUMERIC_RE.search(stripped) or _QUALITATIVE_CELL_RE.fullmatch(stripped)
    )


@dataclass(frozen=True)
class _CellCoverage:
    """How one table's value cells divide up.

    ``expected`` counts the cells that name a compound and print exactly one
    value: those are the readings a reader can attribute. The other three
    counts are the cells that cannot become one, each for its own reason, so a
    table that publishes part of itself says which part it left out.
    """

    expected: int
    no_designation: int
    ambiguous_value: int
    unreadable: int


def _classify_cells(
    table_md: str, legend: Mapping[str, str] | None = None
) -> _CellCoverage:
    """Sort one table's value cells into the readings it can and cannot yield."""
    resolved_legend = dict(extract_qualitative_legend(table_md))
    if legend:
        resolved_legend.update(legend)
    layout = _read_table_layout(
        table_md,
        grade_metric=_graded_table_metric(table_md, resolved_legend),
        grade_symbols=frozenset(resolved_legend),
    )
    if layout is None:
        return _CellCoverage(0, 0, 0, 0)
    expected = no_designation = ambiguous_value = unreadable = 0
    for row in layout.data_rows:
        for label_column, value_column in layout.pairs:
            if value_column >= len(row):
                continue
            cell = _normalize_table_markup(row[value_column]).strip()
            if not cell or _MISSING_VALUE_RE.fullmatch(cell):
                continue
            label = row[label_column].strip() if label_column < len(row) else ""
            if (
                not _is_row_label(label)
                and _column_reference(
                    layout.columns[value_column].text
                    if value_column < len(layout.columns)
                    else ""
                )
                is None
            ):
                # A transposed table names the compound in the column header, so
                # the cell can still become a reading. Without such a header the
                # value names no compound, so it is not a reading yet.
                no_designation += 1
                continue
            if _cell_value_count(cell) > 1:
                ambiguous_value += 1
                continue
            if not _cell_has_activity_value(cell):
                unreadable += 1
                continue
            expected += 1
    return _CellCoverage(
        expected=expected,
        no_designation=no_designation,
        ambiguous_value=ambiguous_value,
        unreadable=unreadable,
    )


def _parse_simple_activity_table(
    table_md: str,
    table_idx: int,
    page_num: int | None,
    *,
    default_target: str | None = None,
    legend: Mapping[str, str] | None = None,
) -> list[ActivityRecord]:
    """Parse a structurally simple activity table without an LLM.

    The parser requires a Markdown separator, an activity metric header, and a
    compound designation beside every value it reports. Numeric values,
    comparison operators, and qualitative tokens go through the same
    normalization contract as LLM results. A cell that cannot be attributed
    stays unparsed, so the caller skips the table instead of guessing.
    """
    # Lazy import to break the parsing ↔ extraction cycle.
    # ``_build_activity_record`` lives with the LLM-orchestration path but
    # the simple-table parser produces the same record shape, so we import
    # it on first call rather than at module load.
    from mbforge.service.pipeline.activity.extraction import _build_activity_record

    resolved_legend = dict(extract_qualitative_legend(table_md))
    if legend:
        resolved_legend.update(legend)
    layout = _read_table_layout(
        table_md,
        grade_metric=_graded_table_metric(table_md, resolved_legend),
        grade_symbols=frozenset(resolved_legend),
    )
    if layout is None:
        return []
    metrics = {column.index: column for column in layout.columns if column.metric}

    records: list[ActivityRecord] = []
    for row_idx, row in enumerate(layout.data_rows):
        for label_column, value_column in layout.pairs:
            if value_column >= len(row):
                continue
            value_text = _normalize_bin_symbol(row[value_column])
            if not _cell_has_activity_value(value_text):
                continue
            if _cell_value_count(value_text) > 1:
                # Two readings merged into one cell: which of them belongs to
                # this row is not printed, so the cell stays unread.
                continue
            # A blank Markdown cell cannot prove a span; OCR may have lost a label.
            label = row[label_column].strip() if label_column < len(row) else ""
            column_reference = None
            if not _is_row_label(label):
                # A transposed table prints the compound in the column header and
                # the condition in the row label (``肝微粒体 | T1/2(min)`` over
                # ``人 | 27.20``). The value belongs to that pair, so the
                # reference comes from the header and the row label becomes the
                # assay subject.
                column_reference = _column_reference(
                    layout.columns[value_column].text
                    if value_column < len(layout.columns)
                    else ""
                )
                if column_reference is None:
                    continue
                label = column_reference
            column = metrics[value_column]
            target = column.target or default_target
            if column_reference is not None:
                # The column header names the compound, not the assay.
                target = row[label_column].strip() if label_column < len(row) else ""
                target = target or default_target
            label_header = (
                layout.columns[label_column].text
                if label_column < len(layout.columns)
                else ""
            )
            record = _build_activity_record(
                {
                    "metric": column.metric,
                    "value": value_text,
                    "value_text": value_text,
                    "unit": column.unit,
                    "operator": "=",
                    "target": target,
                    "raw_text": f"{label}: {column.text} = {value_text}",
                    "confidence": 0.98,
                    "row_label": label,
                    # The column header names the space its row labels are printed in:
                    # ``实施例编号 | 2`` is Example 2 (``@example:2``), not the compound
                    # ``2``. They are different designations throughout this pipeline,
                    # so the header has to decide.
                    "label_space": (
                        ""
                        if column_reference is not None
                        else (
                            "example"
                            if _EXAMPLE_LABEL_HEADER_RE.search(label_header)
                            else "compound"
                        )
                    ),
                },
                table_idx=table_idx,
                page_num=page_num,
                header_metric=column.metric,
                legend=resolved_legend,
                default_target=target,
            )
            record.col_idx = value_column
            # The cell's own coordinates: a reading that cannot point at its row
            # and column is not citable, and re-reading the evidence row later
            # cannot recover which cell the number came from.
            record.row_idx = row_idx
            records.append(record)
    return records


def _simple_activity_table_is_complete(
    table_md: str,
    records: list[ActivityRecord],
    legend: Mapping[str, str] | None = None,
) -> bool:
    """Return whether every declared activity cell was parsed deterministically.

    A cell that names a compound and prints one value is expected to become a
    record: a cell that holds something the parser cannot read leaves
    ``expected`` above ``records`` so the caller skips the table instead of
    publishing part of it. A cell that names no compound, or that holds two
    readings merged into one, is not expected to become anything: it is counted
    and reported by :func:`_table_cell_gaps` instead of withholding the rows
    that were read.
    """
    coverage = _classify_cells(table_md, legend)
    return (
        coverage.expected > 0
        and coverage.expected == len(records)
        and coverage.unreadable == 0
    )


def _table_cell_gaps(
    table_md: str, legend: Mapping[str, str] | None = None
) -> dict[str, int]:
    """Return the cells a table leaves out, by the reason they were left out."""
    coverage = _classify_cells(table_md, legend)
    return {
        "no_designation": coverage.no_designation,
        "ambiguous_value": coverage.ambiguous_value,
    }
