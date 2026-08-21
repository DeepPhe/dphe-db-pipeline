"""Build ``omop.source_to_concept_map`` from DeepPhe codes and resolve them to standard concepts.

DeepPhe tags each concept with a ``classUri`` (its ontology class) and, when available, one or more
UMLS ``CUI`` codifications. This module records those source codes in the CDM ``source_to_concept_map``
and resolves each to a *standard* ``concept_id`` **through the loaded vocabulary** -- directly by
``concept_code`` or via a ``'Maps to'`` relationship. Codes with no mapping resolve to ``0``
("No matching concept"), so the ETL stays referentially valid before/without a full vocabulary while
producing real standard concepts once one is loaded.
"""

from __future__ import annotations

import json
import logging
from datetime import date

from psycopg import Connection

from dphe_db_pipeline.extractor.stored_content import decode_stored_content
from dphe_db_pipeline.postgres import DEEPPHE_SCHEMA, OMOP_SCHEMA, table_ref

logger = logging.getLogger(__name__)

SOURCE_VOCAB_DEEPPHE = "DeepPhe"  # classUri
SOURCE_VOCAB_UMLS = "UMLS"        # CUI codifications

_SRC_CODE_MAX = 50    # source_to_concept_map.source_code is varchar(50)
_SRC_DESC_MAX = 255   # source_code_description is varchar(255)
_END_DATE = date(2099, 12, 31)


def _resolve_target(conn: Connection, code: str, *, schema: str) -> tuple[int, str]:
    """Resolve a source code to (standard concept_id, vocabulary_id) via the loaded vocabulary."""
    concept = table_ref("concept", schema)
    relationship = table_ref("concept_relationship", schema)

    row = conn.execute(
        f"SELECT concept_id, vocabulary_id FROM {concept} "
        f"WHERE concept_code = %s AND standard_concept = 'S' LIMIT 1",
        (code,),
    ).fetchone()
    if row:
        return int(row[0]), str(row[1])

    row = conn.execute(
        f"""
        SELECT c2.concept_id, c2.vocabulary_id
        FROM {concept} c1
        JOIN {relationship} cr
          ON cr.concept_id_1 = c1.concept_id
         AND cr.relationship_id = 'Maps to'
         AND cr.invalid_reason IS NULL
        JOIN {concept} c2
          ON c2.concept_id = cr.concept_id_2
         AND c2.standard_concept = 'S'
        WHERE c1.concept_code = %s
        LIMIT 1
        """,
        (code,),
    ).fetchone()
    if row:
        return int(row[0]), str(row[1])

    return 0, "None"


def build_source_to_concept_map(
    conn: Connection,
    *,
    schema: str = OMOP_SCHEMA,
    deepphe_schema: str = DEEPPHE_SCHEMA,
) -> int:
    """Populate ``source_to_concept_map`` from DeepPhe Concepts.json; return row count."""
    stcm = table_ref("source_to_concept_map", schema)
    files = table_ref("files", deepphe_schema)

    # Collect distinct (source_vocabulary, source_code) -> description.
    entries: dict[tuple[str, str], str] = {}
    rows = conn.execute(
        f"SELECT content, encoding FROM {files} WHERE filename LIKE %s", ("%_Concepts.json",)
    ).fetchall()
    for content, encoding in rows:
        data = json.loads(decode_stored_content(content, encoding))
        for concept in data.get("concepts", []):
            preferred = (concept.get("preferredText") or "")[:_SRC_DESC_MAX]
            class_uri = concept.get("classUri")
            if class_uri:
                entries[(SOURCE_VOCAB_DEEPPHE, str(class_uri)[:_SRC_CODE_MAX])] = preferred
            for codification in concept.get("codifications", []):
                if str(codification.get("source") or "").upper() == "CUI":
                    for cui in codification.get("codes", []):
                        entries[(SOURCE_VOCAB_UMLS, str(cui)[:_SRC_CODE_MAX])] = preferred

    conn.execute(f"TRUNCATE {stcm}")
    today = date.today()
    resolved = 0
    for (source_vocab, code), description in entries.items():
        target_id, target_vocab = _resolve_target(conn, code, schema=schema)
        if target_id:
            resolved += 1
        conn.execute(
            f"""
            INSERT INTO {stcm} (
                source_code, source_concept_id, source_vocabulary_id, source_code_description,
                target_concept_id, target_vocabulary_id, valid_start_date, valid_end_date
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (code, 0, source_vocab, description, target_id, target_vocab, today, _END_DATE),
        )

    if not conn.autocommit:
        conn.commit()
    logger.info(
        "source_to_concept_map: %d source code(s), %d resolved to a standard concept",
        len(entries), resolved,
    )
    return len(entries)


class ConceptResolver:
    """In-memory view of ``source_to_concept_map`` for fast (vocab, code) -> concept_id lookups."""

    def __init__(self, conn: Connection, *, schema: str = OMOP_SCHEMA) -> None:
        stcm = table_ref("source_to_concept_map", schema)
        self._map: dict[tuple[str, str], int] = {}
        for vocab, code, target in conn.execute(
            f"SELECT source_vocabulary_id, source_code, target_concept_id FROM {stcm}"
        ):
            self._map[(str(vocab), str(code))] = int(target)

    def resolve(self, source_vocab: str, code: str | None) -> int:
        if code is None:
            return 0
        return self._map.get((source_vocab, str(code)[:_SRC_CODE_MAX]), 0)

    def classuri(self, class_uri: str | None) -> int:
        return self.resolve(SOURCE_VOCAB_DEEPPHE, class_uri)

    def cui(self, cui: str | None) -> int:
        return self.resolve(SOURCE_VOCAB_UMLS, cui)
