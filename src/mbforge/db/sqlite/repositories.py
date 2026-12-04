"""SQLite repository implementations.

This module is the composition point for a library's persistence adapters.
A domain whose methods are store functions bound to one library root uses
:class:`BoundStore`; the database and review repositories own a connection
lifecycle, so they stay explicit. Application code receives the protocols in
:mod:`mbforge.ports.repositories`, never these classes.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from types import ModuleType
from typing import Any

from mbforge.db import (
    detection_store,
    document_backup,
    document_records,
    label_anchor_store,
    measurements,
    molecule_candidates,
    molecules,
    patent_analysis_store,
    review_store,
    source_evidence,
    table_cell_ocr,
)
from mbforge.db.review_audit import (
    insert_review_item,
    record_review_decision,
)
from mbforge.db.sqlite.database import (
    DatabaseManager,
    record_job_event,
)
from mbforge.db.sqlite.molecule_index import (
    delete_document_molecule_data,
    delete_molecule_from_mol_search,
    delete_molecule_records,
    sync_molecule_fingerprint,
    sync_molecule_to_mol_search,
)
from mbforge.db.sqlite.orphans import (
    reap_orphaned_document_data as _reap_orphaned_document_data,
)
from mbforge.ports.repositories import (
    AnchorRepository,
    ArtifactStore,
    DatabaseRepository,
    DocumentRepository,
    EvidenceRepository,
    LibraryRepositories,
    MeasurementRepository,
    MoleculeRepository,
    PatentAnalysisRepository,
    ReviewRepository,
)

#: Molecule-domain operations that live in a detection or candidate module.
_MOLECULE_EXTRAS: dict[str, Callable[..., Any]] = {
    "load_detections": detection_store.load_detections,
    "save_detections": detection_store.save_detections,
    "detection_counts": detection_store.detection_counts,
    "clear_detections": detection_store.clear_detections,
    "persist_candidates": molecule_candidates.persist_candidates,
    "replace_document_candidates": molecule_candidates.replace_document_candidates,
}

#: Measurement reads answered from the molecule detection tables.
_MEASUREMENT_EXTRAS: dict[str, Callable[..., Any]] = {
    "document_detection_count": molecules.detections.document_detection_count,
    "document_label_numbers": molecules.designations.document_label_numbers,
    "label_evidence_pages": molecules.detections.detection_pages,
}


#: Protocol method → store function where the two names differ.
_EVIDENCE_ALIASES: dict[str, str] = {
    "persist": "persist_source_evidence",
    "get": "get_source_evidence",
    "search": "search_source_evidence",
    "list": "list_source_evidence",
    "at": "source_evidence_at",
}
_ANCHOR_ALIASES: dict[str, str] = {
    "persist": "persist_label_anchors",
    "coverage": "anchor_coverage",
}
_PATENT_ALIASES: dict[str, str] = {
    "load": "load_state",
    "commit": "commit_document_facts",
}
_MEASUREMENT_ALIASES: dict[str, str] = {
    "list": "list_measurements",
    "stats": "dataset_stats",
    "attributions_for": "list_attributions_for",
}


class BoundStore:
    """A set of store modules with one library root bound as the first argument.

    The typed contract is the protocol in ``mbforge.ports.repositories``; this
    adapter only removes one forwarding method per store function. Every bound
    operation takes ``library_root`` first, so the call is ``fn(root, *args)``.
    ``aliases`` maps a protocol method to a differently named store function.
    """

    __slots__ = ("_aliases", "_extra", "_modules", "_root")

    def __init__(
        self,
        root: Path,
        *modules: ModuleType,
        extra: Mapping[str, Callable[..., Any]] | None = None,
        aliases: Mapping[str, str] | None = None,
    ) -> None:
        self._root = root
        self._modules = modules
        self._extra = dict(extra or {})
        self._aliases = dict(aliases or {})

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if name.startswith("__"):
            raise AttributeError(name)
        store_name = self._aliases.get(name, name)
        for module in self._modules:
            target = getattr(module, store_name, None)
            if callable(target):
                return partial(target, self._root)
        target = self._extra.get(name)
        if target is not None:
            return partial(target, self._root)
        raise AttributeError(f"{name!r} is not a store operation")


@dataclass
class SqliteDatabaseRepository:
    """Repository facade over one library's unified SQLite database."""

    _manager: DatabaseManager

    def initialize(self) -> None:
        self._manager.initialize()

    def document_status_counts(self) -> dict[str, int]:
        """Count documents grouped by ``status``."""
        with self._manager.connection() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS c FROM documents GROUP BY status"
            ).fetchall()
        return {row["status"]: int(row["c"]) for row in rows}

    def ping(self) -> None:
        """Open (and initialize) the unified database connection."""
        with self._manager.connection():
            pass

    def delete_molecule_records(self, conn: Any, mol_ids: Iterable[str]) -> int:
        return delete_molecule_records(conn, mol_ids)

    def delete_molecule_from_mol_search(self, conn: Any, mol_id: str) -> None:
        delete_molecule_from_mol_search(conn, mol_id)

    def sync_molecule_to_mol_search(self, conn: Any, mol_id: str) -> None:
        sync_molecule_to_mol_search(conn, mol_id)

    def sync_molecule_fingerprint(self, conn: Any, mol_id: str) -> None:
        sync_molecule_fingerprint(conn, mol_id)

    def delete_document_molecule_data(self, doc_id: str) -> int:
        with self._manager.connection() as conn:
            return delete_document_molecule_data(conn, doc_id)

    def reap_orphaned_document_data(self) -> dict[str, int]:
        with self._manager.connection() as conn:
            return _reap_orphaned_document_data(conn)

    def record_job_event(self, **kwargs: Any) -> None:
        record_job_event(self._manager, **kwargs)

    def snapshot_document(self, doc_id: str) -> dict[str, Any]:
        return document_backup.snapshot_doc_db(self._manager, doc_id)


@dataclass
class SqliteReviewRepository:
    """Repository facade for review queue and audit persistence.

    Owns its connections: every method opens a unified-database transaction so
    callers never thread a ``conn``.
    """

    library_root: Path

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        with DatabaseManager.get(str(self.library_root)).connection() as conn:
            yield conn

    def insert_review_item(self, **kwargs: Any) -> str:
        with self._conn() as conn:
            return insert_review_item(conn, **kwargs)

    def record_review_decision(self, **kwargs: Any) -> None:
        with self._conn() as conn:
            record_review_decision(conn, **kwargs)

    def list_queue(
        self,
        *,
        kind: str | None = None,
        status: str | None = None,
        doc_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[dict[str, Any]], int]:
        with self._conn() as conn:
            return review_store.list_queue(
                conn,
                kind=kind,
                status=status,
                doc_id=doc_id,
                page=page,
                page_size=page_size,
            )

    def get_item(self, kind: str, item_id: str) -> dict[str, Any]:
        with self._conn() as conn:
            return review_store.get_item(conn, kind, item_id)

    def resolve_bound_designations(
        self, doc_id: str, measurement_ids: Sequence[str]
    ) -> int:
        with self._conn() as conn:
            return review_store.resolve_bound_designations(
                conn, doc_id, measurement_ids
            )

    def stats(self, doc_id: str | None = None) -> dict[str, Any]:
        with self._conn() as conn:
            return review_store.stats(conn, doc_id=doc_id)

    def history(self, entity_id: str) -> tuple[str, list[dict[str, Any]]]:
        with self._conn() as conn:
            return review_store.history(conn, entity_id)

    def review_item_status_payload(
        self, item_id: str, kind: str
    ) -> dict[str, Any] | None:
        with self._conn() as conn:
            return review_store.review_item_status_payload(conn, item_id, kind)

    def set_review_item_status(self, item_id: str, kind: str, new_status: str) -> None:
        with self._conn() as conn:
            review_store.set_review_item_status(conn, item_id, kind, new_status)

    def set_molecule_review_status(self, mol_id: str, status: str) -> None:
        with self._conn() as conn:
            review_store.set_molecule_review_status(conn, mol_id, status)

    def set_molecule_name(self, mol_id: str, name: str) -> None:
        with self._conn() as conn:
            review_store.set_molecule_name(conn, mol_id, name)

    def set_molecule_smiles(self, mol_id: str, smiles: str) -> None:
        molecules.catalog.update(
            self.library_root,
            mol_id,
            {"smiles": smiles},
            correction_source="smiles_correction_review",
        )

    def clear_all(self) -> dict[str, int]:
        with self._conn() as conn:
            return review_store.clear_all(conn)


@dataclass
class FilesystemArtifactStore:
    """Repository facade for the PDF page-count probe."""

    def read_pdf_page_count(self, document: Any) -> int:
        from mbforge.db.pdf_probe import read_pdf_page_count

        return read_pdf_page_count(document)


@dataclass
class SqliteRepositories(LibraryRepositories):
    """Repositories for one library root."""

    library_root: Path
    _database: SqliteDatabaseRepository
    _review: SqliteReviewRepository
    _artifacts: FilesystemArtifactStore

    @property
    def database(self) -> DatabaseRepository:
        return self._database

    @property
    def documents(self) -> DocumentRepository:
        return BoundStore(self.library_root, document_records)

    @property
    def evidence(self) -> EvidenceRepository:
        return BoundStore(
            self.library_root,
            source_evidence,
            table_cell_ocr,
            aliases=_EVIDENCE_ALIASES,
        )

    @property
    def anchors(self) -> AnchorRepository:
        return BoundStore(
            self.library_root, label_anchor_store, aliases=_ANCHOR_ALIASES
        )

    @property
    def molecules(self) -> MoleculeRepository:
        return BoundStore(
            self.library_root,
            molecules.catalog,
            molecules.search,
            molecules.detections,
            molecules.designations,
            molecules.corrections,
            molecules.evidence,
            extra=_MOLECULE_EXTRAS,
        )

    @property
    def measurements(self) -> MeasurementRepository:
        return BoundStore(
            self.library_root,
            measurements.queries,
            measurements.writes,
            measurements.attribution,
            measurements.captions,
            extra=_MEASUREMENT_EXTRAS,
            aliases=_MEASUREMENT_ALIASES,
        )

    @property
    def review(self) -> ReviewRepository:
        return self._review

    @property
    def patent_analysis(self) -> PatentAnalysisRepository:
        return BoundStore(
            self.library_root, patent_analysis_store, aliases=_PATENT_ALIASES
        )

    @property
    def artifacts(self) -> ArtifactStore:
        return self._artifacts


def create_repositories(library_root: str | Path) -> SqliteRepositories:
    """Build the SQLite repository set for a library."""

    root = Path(library_root).expanduser().resolve()
    return SqliteRepositories(
        root,
        SqliteDatabaseRepository(DatabaseManager.get(str(root))),
        SqliteReviewRepository(root),
        FilesystemArtifactStore(),
    )


__all__ = [
    "BoundStore",
    "FilesystemArtifactStore",
    "SqliteDatabaseRepository",
    "SqliteRepositories",
    "SqliteReviewRepository",
    "create_repositories",
]
