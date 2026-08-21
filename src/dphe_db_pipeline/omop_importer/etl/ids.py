"""Deterministic integer primary-key allocation for the DeepPhe -> CDM ETL.

CDM primary keys are integers, but DeepPhe identifies patients, documents, mentions, etc. by
string. This module maps each string source key to a stable integer, persisting the assignment in
``deepphe.cdm_id_map`` so re-running the ETL reproduces the same IDs and cross-table references
(e.g. ``note_nlp.note_id`` -> ``note.note_id``) remain consistent.
"""

from __future__ import annotations

import logging

from psycopg import Connection

from dphe_db_pipeline.postgres import DEEPPHE_SCHEMA, table_ref

logger = logging.getLogger(__name__)

# Entity names (one integer sequence each).
PERSON = "person"
NOTE = "note"
NOTE_NLP = "note_nlp"
CONDITION_OCCURRENCE = "condition_occurrence"
MEASUREMENT = "measurement"
OBSERVATION = "observation"
OBSERVATION_PERIOD = "observation_period"


class IdAllocator:
    """Allocate and remember stable integer IDs per (entity, source_key).

    IDs are assigned sequentially per entity starting at 1, seeded from any existing rows so a
    second run continues rather than colliding. Intended for single-threaded ETL use.
    """

    def __init__(self, conn: Connection, schema: str = DEEPPHE_SCHEMA) -> None:
        self._conn = conn
        self._table = table_ref("cdm_id_map", schema)
        self._next: dict[str, int] = {}
        self._cache: dict[tuple[str, str], int] = {}
        self._ensure_table()

    def _ensure_table(self) -> None:
        self._conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {self._table} (
                entity text NOT NULL,
                source_key text NOT NULL,
                cdm_id integer NOT NULL,
                PRIMARY KEY (entity, source_key)
            )
            """
        )
        self._conn.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS uq_cdm_id_map_entity_id "
            f"ON {self._table} (entity, cdm_id)"
        )
        if not self._conn.autocommit:
            self._conn.commit()

    def _seed(self, entity: str) -> None:
        if entity in self._next:
            return
        row = self._conn.execute(
            f"SELECT COALESCE(MAX(cdm_id), 0) FROM {self._table} WHERE entity = %s",
            (entity,),
        ).fetchone()
        self._next[entity] = int(row[0]) if row else 0
        cur = self._conn.execute(
            f"SELECT source_key, cdm_id FROM {self._table} WHERE entity = %s", (entity,)
        )
        for source_key, cdm_id in cur:
            self._cache[(entity, source_key)] = int(cdm_id)

    def allocate(self, entity: str, source_key: str) -> int:
        """Return the stable integer id for ``(entity, source_key)``, assigning one if new."""
        self._seed(entity)
        key = (entity, source_key)
        cached = self._cache.get(key)
        if cached is not None:
            return cached

        self._next[entity] += 1
        cdm_id = self._next[entity]
        self._conn.execute(
            f"INSERT INTO {self._table} (entity, source_key, cdm_id) VALUES (%s, %s, %s)",
            (entity, source_key, cdm_id),
        )
        self._cache[key] = cdm_id
        return cdm_id

    def get(self, entity: str, source_key: str) -> int | None:
        """Return the id for an already-allocated key, or None."""
        self._seed(entity)
        return self._cache.get((entity, source_key))
