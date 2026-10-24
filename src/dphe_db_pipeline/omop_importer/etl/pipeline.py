"""Orchestrate the DeepPhe -> OMOP CDM 5.5 ETL.

Runs the per-table mappers in dependency order against an ``omop`` schema whose tables already
exist (see :func:`cdm.schema.apply_ddl`). Intended to run after the CDM tables and the Standardized
Vocabulary are in place and before primary keys / constraints / indexes are applied.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import date

from psycopg import Connection

from dphe_db_pipeline.omop_importer.cdm import concepts
from dphe_db_pipeline.omop_importer.cdm.schema import CDM_VERSION
from dphe_db_pipeline.omop_importer.etl.attributes import build_attributes
from dphe_db_pipeline.omop_importer.etl.clinical import build_conditions, build_observation_period
from dphe_db_pipeline.omop_importer.etl.crosswalk import (
    ConceptResolver,
    build_source_to_concept_map,
)
from dphe_db_pipeline.omop_importer.etl.ids import IdAllocator
from dphe_db_pipeline.omop_importer.etl.notes import build_notes
from dphe_db_pipeline.omop_importer.etl.person import build_person
from dphe_db_pipeline.postgres import DEEPPHE_SCHEMA, LOOKUP_SCHEMA, OMOP_SCHEMA, table_ref

logger = logging.getLogger(__name__)


def populate_cdm_source(conn: Connection, *, schema: str = OMOP_SCHEMA) -> None:
    """Write the single ``cdm_source`` metadata row describing this CDM instance."""
    cdm_source = table_ref("cdm_source", schema)
    vocabulary = table_ref("vocabulary", schema)

    row = conn.execute(
        f"SELECT vocabulary_version FROM {vocabulary} WHERE vocabulary_id = 'None' LIMIT 1"
    ).fetchone()
    vocabulary_version = row[0] if row and row[0] else "unknown"

    conn.execute(f"TRUNCATE {cdm_source}")
    conn.execute(
        f"""
        INSERT INTO {cdm_source} (
            cdm_source_name, cdm_source_abbreviation, cdm_holder, source_description,
            cdm_etl_reference, source_release_date, cdm_release_date, cdm_version,
            cdm_version_concept_id, vocabulary_version
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            "DeepPhe OMOP CDM",
            "DeepPhe",
            "DeepPhe pipeline",
            "OMOP CDM 5.5 instance generated from DeepPhe NLP output.",
            "dphe_db_pipeline.omop_importer.etl",
            date.today(),
            date.today(),
            CDM_VERSION,
            # The precise "CDM 5.5" metadata concept can be substituted; 0 keeps the FK satisfied
            # with a minimal vocabulary.
            concepts.NO_MATCHING_CONCEPT,
            vocabulary_version,
        ),
    )
    if not conn.autocommit:
        conn.commit()


def run_etl(
    conn: Connection,
    *,
    schema: str = OMOP_SCHEMA,
    staging_schema: str = LOOKUP_SCHEMA,
    deepphe_schema: str = DEEPPHE_SCHEMA,
) -> dict[str, dict[str, int]]:
    """Run all DeepPhe -> CDM mappers in order and return a summary of row counts."""
    allocator = IdAllocator(conn)

    # Build the concept crosswalk first so mappers can resolve DeepPhe codes to standard concepts.
    source_codes = build_source_to_concept_map(conn, schema=schema, deepphe_schema=deepphe_schema)
    resolver = ConceptResolver(conn, schema=schema)

    person = build_person(conn, allocator, schema=schema, staging_schema=staging_schema)
    notes = build_notes(
        conn, allocator, resolver=resolver, schema=schema, deepphe_schema=deepphe_schema
    )
    observation_period = build_observation_period(conn, allocator, schema=schema)
    conditions = build_conditions(conn, allocator, schema=schema, staging_schema=staging_schema)
    attributes = build_attributes(
        conn, allocator, resolver, schema=schema, deepphe_schema=deepphe_schema
    )
    populate_cdm_source(conn, schema=schema)

    summary = {
        "source_to_concept_map": {"source_codes": source_codes},
        "person": asdict(person),
        "note": {
            "notes": notes.notes,
            "note_nlp": notes.note_nlp,
            "skipped_no_person": notes.skipped_no_person,
        },
        "observation_period": asdict(observation_period),
        "condition_occurrence": asdict(conditions),
        "attributes": asdict(attributes),
    }
    logger.info("ETL summary: %s", summary)
    return summary
