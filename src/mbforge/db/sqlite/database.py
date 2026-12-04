"""SQLite database manager — schema creation and connection management.

A single unified database per library (``{root}/library.db``)
holds all business tables: jobs,
semantic cache, molecules, images, relations, detections, evidence, and
the FTS5 search index.
"""

from __future__ import annotations

import functools
import sqlite3
import threading
import weakref
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, ClassVar

from mbforge.db.sqlite.schema import (
    _KB_SCHEMA,
    _MEASUREMENTS_SCHEMA,
    _MOL_FTS,
    _MOL_SCHEMA,
    _PATENT_ANALYSIS_SCHEMA,
    _RELATION_SCHEMA,
    _REVIEW_V12_SCHEMA,
    _SOURCE_EVIDENCE_SCHEMA,
)
from mbforge.foundation.logger import get_logger

logger = get_logger("mbforge.db.sqlite.database")


# Terminal states of a ``jobs`` row. A terminal job is never claimed,
# reclaimed, or transitioned again; the worker and the pipeline router share
# this definition so the queue state machine has a single source of truth.
#
# Bumped whenever the persisted ingest state changes shape. Jobs are
# disposable runtime state, so a version bump rebuilds them instead of
# transforming rows; the canonical DDL in ``schema.py`` is the only shape.
#
# 1 — removed the retired ``detection`` node (molecule detection moved into
#     ``extract``).
# 2 — removed the retired ``join`` node (extract persists evidence directly).
# 3 — replaced per-run queue rows (``run_id``, ``ingest_runs``) with the
#     document-scoped pipeline state (``(doc_id, stage)`` + ``attempt``).
# 4 — replaced per-stage queue rows/DAG/attempt with one ``jobs`` row per
#     processing generation plus ``job_logs``; documents point at
#     ``current_job_id``.
_INGEST_DAG_VERSION = 4


class DatabaseManager:
    """Manages SQLite connections to the library's unified database."""

    #: Managers alive in this process; ``close_all`` walks them at shutdown.
    _instances: ClassVar[weakref.WeakSet[DatabaseManager]] = weakref.WeakSet()

    def __init__(self, library_root: str | Path) -> None:
        from mbforge.foundation.layout import LibraryLayout

        self._root = Path(library_root).expanduser().resolve()
        self._layout = LibraryLayout(library_root)
        self._layout.ensure_library_root()
        self._db_path = self._layout.database_path
        self._lock = threading.Lock()
        # threading.Event gives a clearer double-checked-locking pattern than
        # a plain bool and avoids the (theoretical) re-ordering issues of a
        # naked flag across threads.
        self._initialized = threading.Event()
        # In the unified single-DB layout, each thread gets its own SQLite
        # connection. SQLite connections are bound to the thread that created
        # them (check_same_thread defaults to True), so a single shared
        # connection cannot safely be handed across asyncio thread pools.
        self._local = threading.local()
        DatabaseManager._instances.add(self)

    @staticmethod
    def molecule_schema() -> str:
        """Return SQL for molecule, evidence, activity, patent and FTS tables."""
        return (
            _MOL_SCHEMA
            + _SOURCE_EVIDENCE_SCHEMA
            + _REVIEW_V12_SCHEMA
            + _MEASUREMENTS_SCHEMA
            + _PATENT_ANALYSIS_SCHEMA
            + _RELATION_SCHEMA
            + _MOL_FTS
        )

    @classmethod
    @functools.lru_cache(maxsize=128)
    def get(cls, library_root: str | Path) -> DatabaseManager:
        """Return a cached instance keyed by resolved absolute path."""
        return cls(library_root)

    def initialize(self) -> None:
        if self._initialized.is_set():
            return
        with self._lock:
            if self._initialized.is_set():
                return
            conn = sqlite3.connect(str(self._db_path))
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA foreign_keys=ON")
                # Index creation and large deletes need a temporary store; an
                # unavailable OS temp directory otherwise fails with "unable to
                # open database file" on this filesystem.
                conn.execute("PRAGMA temp_store=MEMORY")
                # The API thread, the queue worker and the pipeline share this
                # file; wait for a writer instead of failing immediately with
                # "database is locked".
                conn.execute("PRAGMA busy_timeout=5000")
                # Collections were removed; drop the retired tables from any
                # existing library database.
                conn.executescript(
                    "DROP TABLE IF EXISTS collection_documents;"
                    "DROP TABLE IF EXISTS collections;"
                )
                # The job-table rebuild must run before the canonical DDL:
                # older queue/log shapes do not match the current indexes.
                self._migrate_ingest_dag(conn)
                conn.executescript(_KB_SCHEMA)
                conn.executescript(DatabaseManager.molecule_schema())
                self._migrate_molecule_schema(conn)
                conn.commit()
            finally:
                conn.close()
            self._initialized.set()
            logger.info("DB initialized: %s", self._db_path)

    @staticmethod
    def _migrate_ingest_dag(conn: sqlite3.Connection) -> None:
        """Rebuild the disposable ingest state for job-scoped rows.

        Jobs, stage dependencies and logs are runtime state: an older database
        carries per-stage queue rows, an attempt generation and a DAG table
        this DAO cannot read. Recreate them from the canonical DDL instead of
        transforming them, add ``documents.current_job_id`` and drop the
        retired ``documents.attempt``. Runs once per database file.
        """
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version >= _INGEST_DAG_VERSION:
            return
        conn.executescript(
            "DROP TABLE IF EXISTS ingest_queue;"
            "DROP TABLE IF EXISTS ingest_stage_deps;"
            "DROP TABLE IF EXISTS ingest_runs;"
            "DROP TABLE IF EXISTS ingest_logs;"
            "DROP TABLE IF EXISTS jobs;"
            "DROP TABLE IF EXISTS job_logs;"
        )
        conn.executescript(_KB_SCHEMA)
        document_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(documents)").fetchall()
        }
        if document_columns and "current_job_id" not in document_columns:
            conn.execute("ALTER TABLE documents ADD COLUMN current_job_id TEXT")
        if document_columns and "attempt" in document_columns:
            conn.execute("ALTER TABLE documents DROP COLUMN attempt")
        conn.execute(f"PRAGMA user_version = {_INGEST_DAG_VERSION}")
        logger.info("Ingest state migrated to job-scoped rows")

    @staticmethod
    def _migrate_molecule_schema(conn: sqlite3.Connection) -> None:
        """Apply additive molecule-schema changes to an existing database.

        ``CREATE TABLE IF NOT EXISTS`` cannot add a column to an existing
        table, so a pre-existing library database needs the new
        ``molecule_detections.evidence_id`` / ``context_text`` and
        ``source_evidence.reading_order`` columns added explicitly. The retired
        ``text_molecule_links`` and ``evidence`` tables (the latter's role now
        lives on ``molecule_detections``) are dropped outright.
        """
        detection_columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(molecule_detections)").fetchall()
        }
        if detection_columns and "evidence_id" not in detection_columns:
            conn.execute("ALTER TABLE molecule_detections ADD COLUMN evidence_id TEXT")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_md_evidence_id "
                "ON molecule_detections(evidence_id)"
            )
            logger.info(
                "Migrated molecule schema: added molecule_detections.evidence_id"
            )
        if detection_columns and "context_text" not in detection_columns:
            conn.execute("ALTER TABLE molecule_detections ADD COLUMN context_text TEXT")
        evidence_columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(source_evidence)").fetchall()
        }
        if evidence_columns and "reading_order" not in evidence_columns:
            conn.execute(
                "ALTER TABLE source_evidence ADD COLUMN reading_order "
                "INTEGER NOT NULL DEFAULT 0"
            )
            logger.info("Migrated source evidence: added reading_order")
        if evidence_columns:
            # The base schema cannot create this index before the column exists
            # on an old table, so it is created here for both fresh and migrated
            # databases.
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_se_doc_page_order "
                "ON source_evidence(doc_id, page, reading_order)"
            )
        document_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(documents)").fetchall()
        }
        if document_columns and "language" not in document_columns:
            conn.execute(
                "ALTER TABLE documents ADD COLUMN language TEXT NOT NULL DEFAULT ''"
            )
            conn.execute("ALTER TABLE documents ADD COLUMN has_text_layer INTEGER")
            conn.execute(
                "ALTER TABLE documents ADD COLUMN family_of TEXT NOT NULL DEFAULT ''"
            )
            logger.info("Migrated documents: added language/has_text_layer/family_of")
        if document_columns and "family_keys" not in document_columns:
            # The comparison keys behind ``family_of``: the printed
            # application/priority digits, so a family link survives a language
            # the text reader cannot read (Korean Hangul, say).
            conn.execute(
                "ALTER TABLE documents ADD COLUMN family_keys TEXT NOT NULL DEFAULT ''"
            )
            logger.info("Migrated documents: added family_keys")
        conn.execute("DROP TABLE IF EXISTS text_molecule_links")
        conn.execute("DROP TABLE IF EXISTS evidence")

    def _thread_connection(self) -> sqlite3.Connection:
        """Return a per-thread SQLite connection for the unified database.

        Connections are lazily created and bound to the calling thread so that
        ``connection()`` can safely be used across ``asyncio.to_thread`` or
        other thread-pool boundaries. The connection stays open across scopes
        (a pooled thread reuses it) until :meth:`close` /
        :meth:`close_all` runs or the thread itself exits.
        """
        if not hasattr(self._local, "conn") or self._local.conn is None:
            self._local.conn = sqlite3.connect(str(self._db_path))
            self._local.conn.row_factory = sqlite3.Row
            self._local.conn.execute("PRAGMA foreign_keys=ON")
            # FTS5 external-content maintenance and large ``IN (...)`` deletes
            # may need a temporary store; keep it in memory so an unavailable
            # OS temp directory cannot fail a delete with "unable to open
            # database file".
            self._local.conn.execute("PRAGMA temp_store=MEMORY")
            self._local.conn.execute("PRAGMA busy_timeout=5000")
        return self._local.conn

    @contextmanager
    def _shared_connection(self) -> Iterator[sqlite3.Connection]:
        """Yield the current thread's connection for the unified database.

        Every scope commits on success and rolls back on failure. Nested
        scopes share the same physical connection within the calling thread.
        """
        conn = self._thread_connection()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """One committed-or-rolled-back scope on the unified database."""
        self.initialize()
        with self._shared_connection() as conn:
            yield conn

    def close(self) -> None:
        """Close this manager's connection for the calling thread."""
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    @classmethod
    def close_all(cls) -> None:
        """Close every manager's connection cached on the calling thread.

        Call after worker pools have drained: another thread's connection can
        only be closed by that thread, so its own exit releases it.
        """
        for manager in list(cls._instances):
            manager.close()

    def __del__(self) -> None:
        with suppress(Exception):
            self.close()

    def execute(
        self,
        sql: str,
        parameters: tuple | list | dict | None = None,
    ) -> list[sqlite3.Row]:
        """Execute a single statement and return all rows.

        Convenience helper for simple CRUD operations. Wrap several statements
        in one ``connection()`` scope when they must commit together.
        """
        parameters = parameters or ()
        with self.connection() as conn:
            return conn.execute(sql, parameters).fetchall()

    def count_documents(self) -> int:
        """Return the number of documents currently tracked in the library."""
        rows = self.execute("SELECT COUNT(*) as cnt FROM documents")
        return rows[0]["cnt"] if rows else 0

    def count_molecules(self) -> int:
        """Return the number of molecules currently persisted."""
        rows = self.execute("SELECT COUNT(*) as cnt FROM molecules")
        return rows[0]["cnt"] if rows else 0

    @property
    def db_path(self) -> Path:
        return self._db_path


def record_job_event(
    db: DatabaseManager,
    *,
    job_id: str,
    doc_id: str | None,
    stage: str,
    level: str,
    message: str,
    data: dict[str, Any] | None = None,
    update_stage: str | None = None,
) -> None:
    """Write a pipeline event to ``job_logs`` and mirror stage progress.

    This is the persistence target for ``runner._maybe_record``. Failures are
    swallowed by the caller so a logging problem never crashes the pipeline.

    ``update_stage`` is the checkpoint column value supplied by the caller
    (the runner validates it against the stage registry); storage does not
    know pipeline stage names.

    The job's terminal ``status`` is intentionally **not** written here: the
    worker/DAO owns it, so this event sink cannot race the claim/finalize path.
    """
    import json
    import time

    db.initialize()
    try:
        with db.connection() as conn:
            data_json = json.dumps(data, ensure_ascii=False) if data else None
            conn.execute(
                """
                INSERT INTO job_logs
                    (job_id, doc_id, stage, level, message, ts_ms, data)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    doc_id or "",
                    stage,
                    level,
                    message,
                    int(time.time() * 1000),
                    data_json,
                ),
            )
            if update_stage is not None:
                conn.execute(
                    """
                    UPDATE jobs
                    SET stage = COALESCE(?, stage),
                        updated_at = ?
                    WHERE id = ? AND status = 'processing'
                    """,
                    (update_stage, int(time.time()), job_id),
                )
        logger.debug("Recorded job event for %s: %s", job_id, message)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to record job event for %s: %s", job_id, exc)
