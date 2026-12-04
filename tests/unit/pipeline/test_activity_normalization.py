"""Regression tests for activity and molecule-reference normalization.

Covers ``mbforge.service.pipeline.activity.normalization``: log/linear scale
conversion, qualitative schemes, unit handling, and the single shared
reference-label key used for activity↔molecule attribution.
"""

from __future__ import annotations

import pytest

from mbforge.domain.patent import label_key_for
from mbforge.service.pipeline.activity.normalization import (
    extract_qualitative_legend,
    normalize_activity_measurement,
    normalize_activity_metric,
    normalize_reference_label,
    normalize_stored_measurement,
)

# (operator, expected comparable operator) — a log metric measures inversely.
_LOG_OPERATOR_CASES: list[tuple[str, str]] = [
    ("<", ">"),
    ("<=", ">="),
    (">=", "<="),
    ("=", "="),
]

# (raw, expected key) — every published spelling shares one compound key.
_LABEL_KEY_CASES: list[tuple[str, str]] = [
    ("化合物20", "20"),
    ("化合物 20", "20"),
    ("compound 20", "20"),
    ("20", "20"),
    ("20a", "20a"),
    ("20A", "20A"),
]


def test_log_metric_converts_to_nm_and_inverts_the_operator() -> None:
    """pIC50 becomes nM and its comparison direction flips, raw scale kept."""
    result = normalize_activity_measurement("pIC50", 6.4, "", ">")

    assert result.metric == "pIC50"
    assert result.value_original == 6.4
    assert result.value_canonical == pytest.approx(398.107, rel=1e-5)
    assert result.unit_canonical == "nM"
    assert result.scale == "log10"
    assert result.operator_original == ">"
    assert result.operator == "<"

    for operator, expected in _LOG_OPERATOR_CASES:
        inverted = normalize_activity_measurement("pIC50", 5.0, "", operator)

        assert inverted.operator_original == operator, operator
        assert inverted.operator == expected, operator
        assert inverted.value_canonical == 10_000.0, operator
        assert inverted.scale == "log10", operator

    # Unicode operators normalize before the log inversion.
    explicit = normalize_activity_measurement("pIC50", 7.0, "", "≥")
    embedded = normalize_activity_measurement("pIC50", "≤ 5.0", "")

    assert explicit.operator_original == ">="
    assert explicit.operator == "<="
    assert explicit.value_canonical == 100.0
    assert embedded.operator_original == "<="
    assert embedded.operator == ">="
    assert embedded.value_canonical == 10_000.0

    # Re-reading a stored canonical inequality must not invert it a second time.
    for original in (None, ">"):
        stored = normalize_stored_measurement(
            "pIC50",
            {
                "original_value": 7.0,
                "original_unit": "",
                "canonical_value": 100.0,
                "operator": "<",
                "operator_original": original,
            },
        )
        assert stored.operator_original == ">"
        assert stored.operator == "<"
        assert stored.value_canonical == 100.0


def test_a_unit_printed_in_the_value_cell_is_honoured_not_dropped() -> None:
    """Patents print the unit inside the cell as often as in its own column.

    US20220401435A1 p73 prints ``| GE0117 | 20.76 μM | 9.79 μM |`` under the
    header ``IC50 concentration (MCs degranulation assay)``, which names no
    unit. Dropping it left all 12 readings on that page unitless and without a
    canonical value even though the document stated the unit; an unrecognized
    word after the number must still not become one.
    """
    for printed in ["20.76 μM", "20.76uM", "20.76 µM", "1.5 μM (n=3)"]:
        lifted = normalize_activity_measurement("IC50", printed)

        assert lifted.value_original in {20.76, 1.5}, printed
        # ``unit_original`` keeps the printed spelling; only the canonical form
        # is normalized.
        assert lifted.unit_original in {"μM", "uM", "µM"}, printed
        assert lifted.unit_canonical == "nM", printed
        assert lifted.value_canonical == lifted.value_original * 1000, printed

    percent = normalize_activity_measurement("inhibition_pct", "85.2%")

    assert percent.unit_canonical == "%"
    assert percent.value_canonical == 85.2

    for printed in ["5 of 10", "40 mg/kg", "2.5"]:
        untouched = normalize_activity_measurement("IC50", printed)

        assert untouched.unit_canonical in {"", None}, printed
        assert untouched.value_canonical is None, printed

    # A second corpus shape: US20210128561A1 p51 states ``μM`` in its own column
    # and prints a percentage *after* the value (``>100 (4%)``). The stated
    # column wins, and the parenthesised percent is not the reading's unit.
    stated = normalize_activity_measurement("IC50", ">100 (4%)", "μM")

    assert stated.unit_original == "μM"
    assert stated.unit_canonical == "nM"
    assert stated.value_canonical == 100_000.0
    assert stated.operator == ">"
    # With no column to state it, that same cell lifts nothing: the percent sits
    # behind a parenthesis, not immediately after the number.
    assert normalize_activity_measurement("IC50", ">100 (4%)").value_canonical is None


def test_linear_units_convert_without_inventing_concentration_units() -> None:
    """Original unit/value survive; percent and fold keep their own branch."""
    converted = normalize_activity_measurement("IC50", 1.5, "μM", "=")

    assert converted.value_original == 1.5
    assert converted.value_canonical == 1500.0
    assert converted.unit_original == "μM"
    assert converted.unit_canonical == "nM"

    for unit in ["cells/mL", "ng/mL"]:
        fallback = normalize_activity_measurement("IC50", 2.5, unit, "=")

        assert fallback.unit_original == unit, unit
        assert fallback.unit_canonical == unit, unit
        assert fallback.value_canonical == 2.5, unit
        assert fallback.scale == "linear", unit

    missing = normalize_activity_measurement("IC50", 2.5)
    assert missing.value_original == 2.5
    assert missing.value_canonical is None
    assert not missing.unit_canonical

    unicode_linear = normalize_activity_measurement("IC50", "≥ 100", "nM")

    assert unicode_linear.operator_original == ">="
    assert unicode_linear.operator == ">="
    assert unicode_linear.value_canonical == 100.0
    assert unicode_linear.scale == "linear"

    percent = normalize_activity_measurement("% inhibition", 95.0, "%", ">")

    assert percent.metric == "inhibition_pct"
    assert percent.value_original == 95.0
    assert percent.value_canonical == 95.0
    assert percent.unit_canonical == "%"
    assert percent.scale == "linear"
    assert percent.operator == ">"

    plain_percent = normalize_activity_measurement("activity", 50.0, "%", "=")

    assert plain_percent.value_canonical == 50.0
    assert plain_percent.unit_canonical == "%"
    assert plain_percent.scale == "linear"

    for unit in ["fold", "x"]:
        fold = normalize_activity_measurement("fold change", 3.2, unit, "<")

        assert fold.metric == "fold_change", unit
        assert fold.value_original == 3.2, unit
        assert fold.value_canonical == 3.2, unit
        assert fold.unit_original == unit, unit
        assert fold.unit_canonical == "fold", unit
        assert fold.scale == "linear", unit
        assert fold.operator == "<", unit


def test_qualitative_values_need_a_legend_to_be_ranked() -> None:
    """Plus grades are intrinsic; letter grades require an explicit legend."""
    plus = normalize_activity_measurement("activity", "+++", "")

    assert plus.measurement_kind == "qualitative"
    assert plus.value_original is None
    assert plus.value_canonical is None
    assert plus.qualitative_raw == "+++"
    assert plus.qualitative_rank == 3
    assert plus.qualitative_scheme == "plus"

    unresolved = normalize_activity_measurement("activity", "A", "")
    # A legend prints the endpoint it bins, not a bare word: ``A = strong`` is not
    # how a patent states a scale, and accepting it let a mobile phase
    # (``A: water with 0.1% formic acid``) become the meaning of a grade.
    legend = extract_qualitative_legend("A = IC50 < 100 nM; B = 100-1000 nM")
    resolved = normalize_activity_measurement("activity", "A", "", legend=legend)

    assert unresolved.qualitative_scheme == "letter_unresolved"
    assert unresolved.qualitative_rank is None
    assert resolved.qualitative_scheme == "legend"
    assert resolved.qualitative_label == "IC50 < 100 nM"
    # A numeric bin states a bound, not a position on a word scale: the rank
    # stays unset (``_qualitative_rank`` ranks ``strong``/``moderate``, not
    # ``< 100 nM``), and the label carries the bound.
    assert resolved.qualitative_rank is None

    # A legend entry states a bound, so a mobile phase or a synthesis step is
    # never accepted as the meaning of a grade.
    for noise in (
        "Mobile phase A: water with 0.1% formic acid",
        "Step D: To a solution of 2-((tert-butyldimethylsilyl)oxy)ethyl methylcarbamate",
        "A: LC-MS",
        "C: 4 alkoxy",
    ):
        assert extract_qualitative_legend(noise) == {}, noise
    # Both spellings of "this letter means": ``表示`` and ``means``.
    assert extract_qualitative_legend('"a" means an IC50 of <10 nM') == {
        "A": "an IC50 of <10 nM"
    }
    # ``(FIGS. 6A-6H)`` must not read as the legend key ``A``.
    assert (
        extract_qualitative_legend(
            "MRGPRX2 activation assays (FIGS. 6A-6H) were obtained"
        )
        == {}
    )

    # ``ND`` means no data. It is not an inactivity grade and must not become
    # rank 0 (which would publish a missing cell as a measurement).
    missing = normalize_activity_measurement("activity", "ND", "")

    assert missing.qualitative_raw == "ND"
    assert missing.qualitative_rank is None
    assert missing.measurement_kind == "qualitative"


def test_metric_and_reference_labels_share_one_normalized_key() -> None:
    """OCR metric variants and every compound spelling collapse to one key."""
    assert normalize_activity_metric("pIC ₅₀") == "pIC50"
    assert normalize_activity_metric("ICso") == "IC50"
    # A trailing letter ``o`` where a digit zero was printed. US20250289792A1
    # prints ``pEC5<sub>0</sub>`` in all six of its activity-table headers and
    # OCR returns ``pEC5o``; unhandled, every one of its 139 readings fell into
    # the ``potency`` catch-all with ``scale=linear`` and no canonical value.
    assert normalize_activity_metric("pEC5o") == "pEC50"
    assert normalize_activity_metric("pIC5o") == "pIC50"
    assert normalize_activity_metric("EC5o") == "EC50"
    # The catch-all is still the answer for a word that names no digit.
    assert normalize_activity_metric("Potency") == "potency"

    for raw, expected in _LABEL_KEY_CASES:
        assert normalize_reference_label(raw).key == expected, raw
        assert label_key_for(raw) == expected, raw

    assert normalize_reference_label("## Compound E001").key == "E001"

    # Example designations are numbered but never compound references.
    for raw in ("Example 20", "Example 5"):
        assert normalize_reference_label(raw).reference_type == "example", raw
    assert normalize_reference_label("Example 20").key == "20"

    assert normalize_reference_label("A").ambiguous is True
    # Chinese example labels index the activity tables of CN patents.
    assert normalize_reference_label("实施例5").key == "5"
    assert normalize_reference_label("实施例5").reference_type == "example"
    assert normalize_reference_label("制备例3").key == "3"


def test_designation_key_accepts_suffixed_series_numbers() -> None:
    """A CN compound series prints a suffix group and a stereochemical prefix.

    ``I-256-A`` and ``cis-I-278`` are printed compound numbers; without them in
    the key space every activity table row that names one loses its reading.
    The keys that already existed must not move.
    """
    from mbforge.domain.patent import designation_key

    assert designation_key("I-256-A") == "I-256-A"
    assert designation_key("I-273-B") == "I-273-B"
    assert designation_key("cis-I-278") == "cis-I-278"
    assert designation_key("trans-I-278") == "trans-I-278"
    # A printed component of an example is its own designation.
    assert designation_key("实施例15 组分 1") == "@example:15组分1"
    assert designation_key("实施例15组分2") == "@example:15组分2"

    # The keys that already existed stay where they were.
    assert designation_key("I-2") == "I-2"
    assert designation_key("1-280") == "1-280"
    assert designation_key("A-1") == "A-1"
    assert designation_key("B-40") == "B-40"
    assert designation_key("化合物77") == "77"
    assert designation_key("实施例 30") == "@example:30"
    assert designation_key("Example 30") == "@example:30"
    # A cell that names nothing stays outside the key space.
    assert designation_key("阳参化合物") == ""


def test_designation_key_accepts_no_hyphen_compound_codes() -> None:
    """US/IL/WO filings name compounds with a letter-and-digit code.

    ``GE0117`` (US20220401435A1) and ``S01`` (WO2022111473A1) are printed both
    in the activity table and beside the drawn structure; without a key the two
    sides never meet and every reading stays unattributed
    (``no_printed_designation``). A metric such as ``IC50`` shares the shape and
    must not become a designation.
    """
    from mbforge.domain.patent import designation_key

    assert designation_key("GE0117") == "GE0117"
    assert designation_key("GE1109") == "GE1109"
    assert designation_key("S01") == "S01"
    assert designation_key("E041") == "E041"
    # The same code read off a crop or printed with a prefix keeps one key.
    assert designation_key("化合物 GE0117") == "GE0117"
    assert designation_key("Compound GE0117") == "GE0117"
    assert normalize_reference_label("GE0117").reference_type == "compound"
    assert normalize_reference_label("S01").key == "S01"

    # Values and formulas share the shape but name no compound.
    for value in ("IC50", "EC50", "KI", "KD", "IC90", "C20H23BO6", "C7H5F2N3"):
        assert designation_key(value) == "", value


def test_a_new_compound_series_is_added_by_configuration_not_source(
    patch_config,
) -> None:
    """A filing's new series code extends the grammar without moving old keys.

    ``ABC-1234`` matches no built-in shape (three letters exceed the two-letter
    series prefix). Adding it as a configured pattern makes the table row and
    the drawing resolve to one key; the blocklist still rejects a metric token.
    """
    import mbforge.domain.patent as patent_domain

    assert patent_domain.designation_key("ABC-1234") == ""
    patch_config(
        lambda cfg: setattr(
            cfg.patent_rules,
            "designation_patterns",
            [r"[A-Z]{3}-\d{4}"],
        )
    )
    assert patent_domain.designation_key("ABC-1234") == "ABC-1234"
    assert patent_domain.designation_key("化合物77") == "77"  # old keys intact
    patch_config(
        lambda cfg: setattr(cfg.patent_rules, "designation_not_a_code", ["ABC-1234"])
    )
    assert patent_domain.designation_key("ABC-1234") == ""


def test_example_reference_keeps_a_printed_variant_suffix() -> None:
    """``实施例 45-P1`` is not the example ``45``.

    A variant suffix is part of the printed designation: dropping it would
    merge two different rows of the activity table into one key.
    """
    from mbforge.service.pipeline.activity.normalization import (
        normalize_reference_label,
    )

    variant = normalize_reference_label("实施例 45-P1")
    assert variant.key == "45-P1"
    assert variant.reference_type == "example"

    plain = normalize_reference_label("实施例 45")
    assert plain.key == "45"
    assert variant.key != plain.key
