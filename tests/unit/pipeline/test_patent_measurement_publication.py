"""Patent readings reach SQL without a structure, and none are collapsed.

Functions under test: ``publish_document_facts``, ``measurement_records``,
and ``measurement_attributions``.

The regression this file guards: the publication path used to keep only readings
that resolved to a structure and then only the **first** reading per molecule, so
a document's other assays, targets and doses never reached the database.
"""

from __future__ import annotations

from pathlib import Path

from mbforge.contracts.measurement import MeasurementQuery
from mbforge.service.pipeline.patent.artifact import PatentFactsArtifact
from mbforge.service.pipeline.patent.measurement_records import (
    measurement_attributions,
    measurement_records,
)
from mbforge.service.ports import get_repositories
from mbforge.service.use_cases.documents.patent_facts import publish_document_facts


def _measurement(
    measurement_id: str,
    *,
    entry_id: str | None,
    metric: str,
    value: float,
    unit: str = "nM",
    target: str = "EGFR",
    page: int = 2,
    row_idx: int = 1,
) -> dict:
    return {
        "measurement_id": measurement_id,
        "doc_id": "doc-1",
        "compound_entry_id": entry_id,
        "assay_method_id": "assay-1",
        "mol_id": None,
        "metric": metric,
        "linking_status": "linked",
        "value": {
            "raw_text": str(value),
            "operator": "=",
            "original_value": value,
            "original_unit": unit,
            "canonical_value": value,
            "canonical_unit": unit,
            "qualitative_value": "",
            "qualitative_rank": None,
            "qualitative_scheme": "",
            "qualitative_label": "",
        },
        "evidence_ids": [f"ev-{measurement_id}"],
        "provenance": {
            "reference_raw": entry_id or "",
            "reference_key": entry_id or "",
            "reference_type": "compound",
            "column_target": target,
        },
        "page_num": page,
        "table_idx": 0,
        "row_idx": row_idx,
        "col_idx": 1,
    }


def test_two_readings_of_one_structure_are_both_stored(tmp_library: Path) -> None:
    """One structure with two assays keeps both readings, not just the first."""
    artifact = PatentFactsArtifact(
        doc_id="doc-1",
        entries=[
            {
                "entry_id": "entry-1",
                "doc_id": "doc-1",
                "label_key": "1",
                "entity_id": "CCO",
            }
        ],
        assay_methods=[
            {
                "assay_method_id": "assay-1",
                "doc_id": "doc-1",
                "target": "EGFR",
                "system": "human",
                "assay_type": "binding",
            }
        ],
        measurements=[
            _measurement("m-ic50", entry_id="entry-1", metric="IC50", value=12.0),
            _measurement(
                "m-ki",
                entry_id="entry-1",
                metric="Ki",
                value=3.5,
                target="MRGPRX1",
                row_idx=2,
            ),
        ],
    )

    publish_document_facts(
        tmp_library,
        doc_id="doc-1",
        artifact=artifact,
        evidence_signature="sig-1",
        candidates=(),
    )

    rows = get_repositories(str(tmp_library)).measurements.list(
        MeasurementQuery(doc_id="doc-1")
    )

    assert [row["measurement_id"] for row in rows] == ["m-ic50", "m-ki"]
    assert [row["metric"] for row in rows] == ["IC50", "Ki"]
    assert [row["original_value"] for row in rows] == [12.0, 3.5]
    # A selectivity column's explicit target overrides the shared assay target.
    assert [row["target"] for row in rows] == ["EGFR", "MRGPRX1"]
    assert {row["species"] for row in rows} == {"human"}


def test_reading_without_a_structure_is_stored_without_attribution(
    tmp_library: Path,
) -> None:
    """The common case: a printed reading no structure owns is still stored."""
    artifact = PatentFactsArtifact(
        doc_id="doc-1",
        entries=[{"entry_id": "entry-1", "doc_id": "doc-1", "label_key": "1"}],
        measurements=[
            _measurement("m-orphan", entry_id="entry-1", metric="IC50", value=60.7),
            _measurement("m-bare", entry_id=None, metric="IC50", value=8.0, row_idx=2),
        ],
    )

    publish_document_facts(
        tmp_library,
        doc_id="doc-1",
        artifact=artifact,
        evidence_signature="sig-1",
        candidates=(),
    )

    repositories = get_repositories(str(tmp_library))
    rows = repositories.measurements.list(MeasurementQuery(doc_id="doc-1"))
    assert [row["measurement_id"] for row in rows] == ["m-orphan", "m-bare"]
    assert repositories.measurements.attributions_for(["m-orphan", "m-bare"]) == {}

    stats = repositories.measurements.stats("doc-1")
    assert stats.total == 2
    assert stats.attributed == 0


def test_republishing_replaces_readings_instead_of_duplicating(
    tmp_library: Path,
) -> None:
    """A re-run rewrites the document's readings; it never accumulates them."""
    artifact = PatentFactsArtifact(
        doc_id="doc-1",
        measurements=[_measurement("m-1", entry_id=None, metric="IC50", value=5.0)],
    )
    publish_document_facts(
        tmp_library,
        doc_id="doc-1",
        artifact=artifact,
        evidence_signature="sig-1",
    )
    publish_document_facts(
        tmp_library,
        doc_id="doc-1",
        artifact=artifact,
        evidence_signature="sig-1",
    )

    rows = get_repositories(str(tmp_library)).measurements.list(
        MeasurementQuery(doc_id="doc-1")
    )
    assert [row["measurement_id"] for row in rows] == ["m-1"]


def test_attribution_resolves_through_the_cited_entry(tmp_library: Path) -> None:
    """A reading whose entry carries a structure attributes to that structure."""
    artifact = PatentFactsArtifact(
        doc_id="doc-1",
        entries=[
            {
                "entry_id": "entry-1",
                "doc_id": "doc-1",
                "label_key": "1",
                "entity_id": "CCO",
            }
        ],
        measurements=[
            _measurement("m-1", entry_id="entry-1", metric="IC50", value=12.0)
        ],
    )

    publish_document_facts(
        tmp_library,
        doc_id="doc-1",
        artifact=artifact,
        evidence_signature="sig-1",
    )

    repositories = get_repositories(str(tmp_library))
    links = repositories.measurements.attributions_for(["m-1"])
    assert [link["mol_id"] for link in links["m-1"]] == ["CCO"]

    stats = repositories.measurements.stats("doc-1")
    assert (stats.total, stats.attributed) == (1, 1)


def test_records_keep_every_reading_and_attributions_only_the_resolved() -> None:
    """Pure projection: no filtering by structure, links only where resolved."""
    measurements = [
        _measurement("m-1", entry_id="entry-1", metric="IC50", value=12.0),
        _measurement("m-2", entry_id="entry-2", metric="Ki", value=4.0, row_idx=2),
    ]
    entries = [
        {"entry_id": "entry-1", "entity_id": "CCO"},
        {"entry_id": "entry-2", "entity_id": None},
    ]

    records = measurement_records(doc_id="doc-1", measurements=measurements)
    attributions = measurement_attributions(
        doc_id="doc-1",
        records=records,
        measurements=measurements,
        entries=entries,
    )

    assert len(records) == 2
    assert [item.measurement_id for item in attributions] == ["m-1"]
    assert attributions[0].mol_id == "CCO"
    assert all(record.evidence_grade == "measured" for record in records)


def test_republishing_keeps_an_agent_adjudication(tmp_library: Path) -> None:
    """A decision made from the page outlives every later Patent re-run.

    A run recomputes its own rule links, but deleting the readings took a human
    or agent link with them whenever the reading survived — CN119504738A lost
    its two agent-decided links on every re-run and they had to be written
    again.
    """
    from mbforge.db.measurements.writes import replace_document_measurements
    from mbforge.db.molecules.catalog import create as create_molecule

    create_molecule(tmp_library, "CCO", "CCO", "CCO", "compound-1", "image")
    artifact = PatentFactsArtifact(
        doc_id="doc-1",
        measurements=[_measurement("m-1", entry_id=None, metric="IC50", value=5.0)],
    )
    publish_document_facts(
        tmp_library,
        doc_id="doc-1",
        artifact=artifact,
        evidence_signature="sig-1",
    )
    repositories = get_repositories(str(tmp_library))
    repositories.measurements.bind_attribution(
        measurement_id="m-1",
        mol_id="CCO",
        doc_id="doc-1",
        evidence_id="ev-1",
        method="agent",
        confidence=0.9,
    )

    publish_document_facts(
        tmp_library,
        doc_id="doc-1",
        artifact=artifact,
        evidence_signature="sig-1",
    )

    links = repositories.measurements.attributions_for(["m-1"])
    assert [link["method"] for link in links["m-1"]] == ["agent"]
    assert repositories.measurements.stats("doc-1").attributed == 1

    # A link whose reading no longer exists is dropped instead of orphaned.
    replace_document_measurements(tmp_library, "doc-1", [])
    assert repositories.measurements.stats("doc-1").total == 0
    assert not repositories.measurements.attributions_for(["m-1"]).get("m-1")


def test_a_republish_keeps_an_agent_adjudication_whose_reading_returns(
    tmp_library: Path,
) -> None:
    """A re-published reading keeps the agent link made about it.

    The publication deletes a document's readings and re-inserts the ones the
    new run minted, in one transaction. A measurement id is a content hash, so
    the same reading comes back under the same id and its link is re-attached;
    a reading that does not come back drops its link rather than resurrecting
    it. Nothing parks the links in a second table, so a cleared document leaves
    nothing behind: once the readings are gone the links are gone with them.
    """
    from mbforge.db.molecules.catalog import create as create_molecule
    from mbforge.db.sqlite.database import DatabaseManager

    create_molecule(tmp_library, "CCO", "CCO", "CCO", "compound-1", "image")
    artifact = PatentFactsArtifact(
        doc_id="doc-1",
        measurements=[_measurement("m-1", entry_id=None, metric="IC50", value=5.0)],
    )
    publish_document_facts(
        tmp_library,
        doc_id="doc-1",
        artifact=artifact,
        evidence_signature="sig-1",
    )
    repositories = get_repositories(str(tmp_library))
    repositories.measurements.bind_attribution(
        measurement_id="m-1",
        mol_id="CCO",
        doc_id="doc-1",
        evidence_id="ev-1",
        method="agent",
        confidence=0.9,
    )

    # Re-publishing the same reading restores the link by measurement id.
    publish_document_facts(
        tmp_library,
        doc_id="doc-1",
        artifact=artifact,
        evidence_signature="sig-2",
    )
    links = repositories.measurements.attributions_for(["m-1"])
    assert [link["method"] for link in links["m-1"]] == ["agent"]

    # A reading that no longer exists takes its link with it.
    publish_document_facts(
        tmp_library,
        doc_id="doc-1",
        artifact=PatentFactsArtifact(
            doc_id="doc-1",
            measurements=[_measurement("m-2", entry_id=None, metric="IC50", value=9.0)],
        ),
        evidence_signature="sig-3",
    )
    assert not repositories.measurements.attributions_for(["m-1"]).get("m-1")

    # A pipeline clear drops readings and links together, leaving no parked row.
    from mbforge.db.sqlite.molecule_index import delete_document_molecule_data

    db = DatabaseManager.get(str(tmp_library))
    with db.connection() as conn:
        delete_document_molecule_data(conn, "doc-1")
    assert not repositories.measurements.attributions_for(["m-2"]).get("m-2")
